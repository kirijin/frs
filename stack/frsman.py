#!/usr/bin/env python3
"""frsman.py - the Free-Redacted Stack runtime manager (Windows + macOS).

Commands:
  status                    task states + endpoint health + roster size
  health                    per-lane smoke suite (scripts/smoke.py)
  keys list                 canonical env key NAMES (values never printed)
  keys import [FILE]        import API-ish keys (default: scan the legacy env)
  check                     updateability: origin commit vs the installed stamp
  check-notify              check + notification (the macOS timer entry point)
  update [--force]          fetch origin, stage, run the gates, swap, reload
  uninstall                 remove tasks + stack (keys backed up first)

Same state schema as the Linux frs (~/.config/frs/state.json). Pure
stdlib. The task layer dispatches by platform: schtasks on Windows,
launchd (LaunchAgents frs.*.plist + bootout/kickstart) on macOS; on
other hosts the file swap happens and the reload step reports n/a - the
Linux frs CLI owns service management there.
"""
import json
import os
import subprocess
import sys
import urllib.request
import urllib.error

HOME = os.path.expanduser("~")
ROOT = os.path.join(HOME, ".redact-proxy")
CONF = os.path.join(HOME, ".config", "frs")
ENVF = os.path.join(CONF, ".env")
STATE = os.path.join(CONF, "state.json")
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
UA = "redactproxy/1.0"
if IS_MAC and not os.environ.get("SSL_CERT_FILE"):
    try:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
    except Exception:
        pass
CARRIER = "http://127.0.0.1:8130"
GSB = "http://127.0.0.1:20133"


def state_read():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def state_write(s):
    os.makedirs(CONF, exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1)


def state_get(key, default=""):
    cur = state_read()
    for part in key.replace('["', ".").replace('"]', ".").split("."):
        if not part:
            continue
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur if cur is not None else default


def state_set(key, value):
    s = state_read()
    parts = [p.strip('"][') for p in key.replace('["', ".").replace('"]', ".").split(".") if p]
    cur = s
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value
    state_write(s)


def http(url, method="GET", data=None, headers=None, timeout=45):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:400]
    except Exception as e:
        return None, (type(e).__name__ + ": " + str(e)[:120]).encode()


LAUNCH_PLIST = {
    "frs-carrier": "frs.carrier.plist",
    "frs-gsb": "frs.gsb.plist",
}


def _launch_label(name):
    """frs-carrier -> frs.carrier (the launchd label for a task name)."""
    return name.replace("-", ".")


def _gui_domain():
    return "gui/%d" % os.getuid()


def task_cycle(name):
    """Windows: /end then /run. macOS: kickstart -k (launchd restarts the
    label; the carrier's drain handler protects in-flight requests).
    n/a elsewhere (the Linux frs CLI owns service management there)."""
    if IS_WIN:
        subprocess.run(["schtasks", "/end", "/tn", name], capture_output=True)
        r = subprocess.run(["schtasks", "/run", "/tn", name], capture_output=True, text=True)
        return "task %s reloaded" % name if r.returncode == 0 else "task %s reload failed" % name
    if IS_MAC:
        r = subprocess.run(["launchctl", "kickstart", "-k",
                            "%s/%s" % (_gui_domain(), _launch_label(name))],
                           capture_output=True, text=True)
        return "service %s reloaded" % _launch_label(name) if r.returncode == 0 else "service %s reload failed: %s" % (_launch_label(name), r.stderr.strip()[:80])
    return "task reload: n/a on this host (use the platform service manager)"


def task_state(name):
    if IS_WIN:
        r = subprocess.run(["schtasks", "/query", "/tn", name], capture_output=True, text=True)
        return "registered" if r.returncode == 0 else "not registered"
    if IS_MAC:
        r = subprocess.run(["launchctl", "print", "%s/%s" % (_gui_domain(), _launch_label(name))],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return "not registered"
        return "registered, running" if "state = running" in r.stdout else "registered"
    return "n/a"


def probe(url, timeout=8):
    st, _ = http(url, timeout=timeout)
    return st == 200


def human_name(comp):
    return {"carrier": "The AI proxy", "opencode": "The OpenCode bridge",
            "gsb": "The Gemini bridge"}.get(comp, comp)


def api_json(url):
    """Returns (payload, err) - err is a human sentence for the failure class."""
    st, body = http(url, timeout=30, headers={"Accept": "application/vnd.github+json"})
    if st != 200:
        if st == 404:
            return None, "the stamped repository was not found - verify the origin"
        if st == 403:
            return None, "the update server rate-limited the check - will retry"
        return None, "could not reach the update server - will retry"
    try:
        return json.loads(body), None
    except Exception:
        return None, "unparseable response from the update server"
    st, body = http(url, timeout=30, headers={"Accept": "application/vnd.github+json"})
    if st != 200:
        return None
    try:
        return json.loads(body)
    except Exception:
        return None


def _semver_key(tag):
    """vX.Y.Z -> (X, Y, Z); None for anything unparseable."""
    import re
    m = re.match(r"^v(\d+)\.(\d+)\.(\d+)$", tag.strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def latest_release_tag():
    """The newest vX.Y.Z tag on the origin repo, semver-sorted. None = unknown."""
    import re
    repo = state_get("repo")
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
        return None
    st, body = http("https://api.github.com/repos/%s/tags?per_page=100" % repo, timeout=30)
    if st != 200:
        return None
    try:
        names = [t.get("name", "") for t in json.loads(body)]
    except Exception:
        return None
    pairs = sorted((_semver_key(n), n) for n in names if _semver_key(n))
    return pairs[-1][1] if pairs else None


def upd_newness():
    """Per-component newness: origin commit vs the installed stamp."""
    s = state_read()
    repo = s.get("repo") or ""
    ref = (s.get("ref") or "main").strip('"')
    stamp = (s.get("resolved_commit") or "").strip('"')
    stamp_is_sha = len(stamp) == 40 and all(c in "0123456789abcdef" for c in stamp.lower())
    def _entry(new, detail):
        return {"new": new, "detail": detail}
    res = {"carrier": _entry(None, "no repo stamped - run the installer"),
           "opencode": _entry(None, "managed via WSL2 - check inside the distro"),
           "gsb": _entry(None, "no release stamp - treated as current")}
    if repo and ref.startswith("v"):
        # tag-pinned install: the anchor is ruleset-immovable, so the head
        # probe is meaningless - compare against the newest release tag
        latest = latest_release_tag()
        if not latest:
            res["carrier"] = _entry(None, "could not list origin tags - will retry")
        else:
            ki, kl = _semver_key(ref), _semver_key(latest)
            if ki is None or kl is None:
                res["carrier"] = _entry(None, "unparseable release tags (%s vs %s) - will retry" % (ref, latest))
            elif kl > ki:
                res["carrier"] = _entry(True, "installed %s -> release %s" % (ref, latest))
            else:
                res["carrier"] = _entry(False, "current")
    elif repo:
        j, cerr = api_json("https://api.github.com/repos/%s/commits/%s" % (repo, ref))
        if j and j.get("sha"):
            if not stamp:
                res["carrier"] = _entry(False, "no installed stamp - treated as current")
            elif not stamp_is_sha:
                res["carrier"] = _entry(False, "installed ref %s (commit stamp unavailable) - treated as current" % stamp)
            elif j["sha"] != stamp:
                res["carrier"] = _entry(True, "installed %s -> origin %s" % (stamp[:7], j["sha"][:7]))
            else:
                res["carrier"] = _entry(False, "current")
        else:
            res["carrier"] = _entry(None, cerr or "could not reach the update server - will retry")
    j, gerr = api_json("https://api.github.com/repos/azrinaldi/gemini-stealth-bridge/releases/latest")
    ver = (s.get("gsb_ver") or "").strip('"')
    if j and j.get("tag_name"):
        if ver and j["tag_name"] != ver:
            res["gsb"] = _entry(True, "installed %s -> release %s" % (ver, j["tag_name"]))
        else:
            res["gsb"] = _entry(False, "current")
    elif gerr:
        res["gsb"] = _entry(None, gerr)
    else:
        res["gsb"] = _entry(None, "no release stamp - treated as current")
    return res


def cmd_status():
    print("== tasks")
    print("  frs-carrier:", task_state("frs-carrier"))
    print("  frs-gsb    :", task_state("frs-gsb"))
    print("== endpoints")
    st, body = http(CARRIER + "/__health", timeout=8)
    if st == 200:
        h = json.loads(body)
        lanes = h.get("routes", {})
        up = sum(1 for v in lanes.values() if v)
        print("  carrier : ok, %s catalog models, %d/%d lanes up" % (h.get("catalog_models", "?"), up, len(lanes)))
    else:
        print("  carrier :", st or "unreachable")
    st, body = http(GSB + "/health", timeout=8)
    if st == 200:
        h = json.loads(body)
        print("  gsb     : ok, accounts=%s" % h.get("accounts", "?"))
    else:
        print("  gsb     :", st or "unreachable")
    st, body = http(CARRIER + "/v1/models", timeout=15)
    if st == 200:
        rows = json.loads(body).get("data", [])
        import collections
        by = collections.Counter(r.get("ctx_source", "?") for r in rows)
        print("  roster  : %s models | ctx_source: %s" % (len(rows), dict(by)))
    return 0


def cmd_health():
    smoke = os.path.join(ROOT, "scripts", "smoke.py")
    if not os.path.isfile(smoke):
        print("smoke.py not staged - run the installer")
        return 1
    env = dict(os.environ, REDACT_DOTENV=ENVF)
    r = subprocess.run([sys.executable, smoke], env=env)
    return r.returncode


def cmd_keys(args):
    sub = args[0] if args else "list"
    if sub == "list":
        names = []
        if os.path.isfile(ENVF):
            for l in open(ENVF, encoding="utf-8", errors="replace"):
                l = l.strip()
                if l and not l.startswith("#") and "=" in l:
                    names.append(l.split("=", 1)[0])
        print("%d keys in %s (values never printed):" % (len(names), ENVF))
        for n in names:
            print("  ", n)
        return 0
    if sub == "import":
        src = args[1] if len(args) > 1 else os.path.join(HOME, ".hermes", ".env")
        if not os.path.isfile(src):
            print("source env not found:", src)
            return 1
        have = set()
        if os.path.isfile(ENVF):
            for l in open(ENVF, encoding="utf-8", errors="replace"):
                l = l.strip()
                if l and not l.startswith("#") and "=" in l:
                    have.add(l.split("=", 1)[0])
        imported = 0
        with open(ENVF, "a", encoding="utf-8") as out:
            for l in open(src, encoding="utf-8", errors="replace"):
                l = l.strip()
                if not l or l.startswith("#") or "=" not in l:
                    continue
                k = l.split("=", 1)[0]
                if k in have:
                    continue
                if not any(t in k for t in ("API_KEY", "_KEY")):
                    continue
                out.write(l + "\n")
                have.add(k)
                imported += 1
        print("imported %d keys from %s" % (imported, src))
        return 0
    print("unknown keys subcommand:", sub)
    return 1


def cmd_check_notify():
    """The notifier surface (the launchd timer entry point on macOS).
    Same contract as the Windows frs-notify.ps1: check -> notification
    center via osascript; no surface (headless) -> the update-available
    marker. Fires every 6h via StartInterval - no throttle state."""
    res = upd_newness()
    new = [c for c in ("carrier", "opencode", "gsb") if res[c]["new"] is True]
    if not new:
        print("nothing new - no notification")
        return 0
    names = {"carrier": "the AI proxy", "opencode": "the OpenCode bridge",
             "gsb": "the Gemini bridge"}
    lines = ["* %s: %s" % (names[c], res[c]["detail"]) for c in new]
    marker = os.path.join(CONF, "update-available.json")
    one = "; ".join(l[2:] for l in lines).replace("\\", "").replace('"', "'")
    body = ("\n".join(lines) + "\n\nTo install: run frsman update in the stack folder.")
    try:
        r = subprocess.run(["osascript", "-e",
                            'display notification "%s" with title "Free-Redacted Stack"' % one],
                           capture_output=True, text=True, timeout=20)
        if r.returncode == 0:
            print("notified via notification center: " + ", ".join(new))
            return 0
        print("osascript rc %s: %s" % (r.returncode, r.stderr.strip()[:80]))
    except Exception as e:
        print("osascript failed:", str(e)[:80])
    os.makedirs(CONF, exist_ok=True)
    with open(marker, "w", encoding="utf-8") as f:
        f.write("new: " + ", ".join(new) + "\n")
    print("no notification surface - marker written: " + marker)
    return 0


def cmd_check(as_json=False):
    res = upd_newness()
    if as_json:
        print(json.dumps(res))
        return 0
    any_new = False
    for comp in ("carrier", "opencode", "gsb"):
        r = res[comp]
        label = human_name(comp)
        if r["new"] is True:
            any_new = True
            print("%s: %s (%s)" % (label, r["detail"], "auto-update subject" if comp == "carrier" else "auto-update off"))
        elif r["new"] is False:
            print("%s: %s" % (label, r["detail"]))
        else:
            print("%s: %s" % (label, r["detail"]))
    if not any_new:
        print("Everything is up to date - nothing to install.")
    return 0


def run_gates(root):
    """The portable gate subset, against a staged root."""
    import py_compile
    for f in ("redactproxy.py",):
        try:
            py_compile.compile(os.path.join(root, f), doraise=True)
        except py_compile.PyCompileError as e:
            print("gate FAIL: staged proxy does not compile:", str(e)[:120])
            return False
    ok = True
    for t in ("test_ordering.py", "test_failover_guard.py", "test_compaction.py"):
        tf = os.path.join(root, t)
        if not os.path.isfile(tf):
            continue
        env = dict(os.environ, REDSRC=root)
        r = subprocess.run([sys.executable, tf], capture_output=True, text=True, env=env)
        if r.returncode != 0:
            print("gate FAIL: %s" % t)
            ok = False
        else:
            print("gate PASS: %s" % t)
    return ok


def fetch_stage(ref):
    """Fetch the origin tarball and stage it flat. Returns the stage dir."""
    import tarfile, tempfile, re
    repo = state_get("repo")
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
        print("stamped repo looks invalid (%r) - refusing to fetch" % repo[:40])
        return None
    stage = tempfile.mkdtemp(prefix="frs-stage-")
    tarball = os.path.join(stage, "..", "frs-stack.tar.gz")
    url = "https://codeload.github.com/%s/tar.gz/refs/heads/%s" % (repo, ref)
    st, body = http(url, timeout=120)
    if st != 200:
        url = "https://codeload.github.com/%s/tar.gz/refs/tags/%s" % (repo, ref)
        st, body = http(url, timeout=120)
    if st != 200:
        print("stack fetch failed (%s)" % st)
        return None
    tf = tarball
    with open(tf, "wb") as f:
        f.write(body)
    with tarfile.open(tf, "r:gz") as t:
        try:
            t.extractall(stage, filter="data")
        except TypeError:   # python < 3.12 without the filter param
            t.extractall(stage)
    # the tree has one top-level dir - flatten
    entries = [e for e in os.listdir(stage) if os.path.isdir(os.path.join(stage, e))]
    if len(entries) == 1 and not os.path.isfile(os.path.join(stage, "frs")):
        inner = os.path.join(stage, entries[0])
        for e in os.listdir(inner):
            os.rename(os.path.join(inner, e), os.path.join(stage, e))
        os.rmdir(inner)
    return stage


def cmd_update(args):
    force = "--force" in args
    res = upd_newness()
    if res["carrier"]["new"] is not True and not force:
        if res["carrier"]["new"] is False:
            print("Everything is already up to date - nothing to install.")
        else:
            print(res["carrier"]["detail"])
        return 0
    s = state_read()
    ref = (s.get("ref") or "main").strip('"')
    if ref.startswith("v"):
        latest = latest_release_tag()
        if latest and latest != ref:
            ref = latest
            print("update target: origin release %s" % ref)
    stage = fetch_stage(ref)
    if not stage:
        return 1
    # flat-stage exactly like the installer does (the repo tree nests under
    # stack/; the runtime is flat) - the gates and the swap need that layout
    import shutil, tempfile
    flat = tempfile.mkdtemp(prefix="frs-flat-")
    missing = []
    for f in ("redactproxy.py", "frsman.py", "test_ordering.py",
              "test_failover_guard.py", "test_compaction.py", "smoke.py",
              "agentic-probe.py", "agents.py"):
        src = os.path.join(stage, "stack", f)
        if os.path.isfile(src):
            shutil.copy(src, os.path.join(flat, f))
    for f in ("catalog.json", "routes.json", "rules.json"):
        src = os.path.join(stage, "stack", "templates", f)
        if os.path.isfile(src):
            shutil.copy(src, os.path.join(flat, f))
    if not os.path.isfile(os.path.join(flat, "redactproxy.py")):
        missing.append("redactproxy.py")
    if missing:
        print("fetched tree is missing:", ", ".join(missing))
        return 1
    if not run_gates(flat):
        print("gates failed - the previous version stays live")
        return 1
    # swap: the flat files -> ROOT, the live redactproxy.py -> .prev
    prev = os.path.join(ROOT, "redactproxy.py.prev")
    if os.path.isfile(os.path.join(ROOT, "redactproxy.py")):
        os.replace(os.path.join(ROOT, "redactproxy.py"), prev)
    for f in ("redactproxy.py", "frsman.py", "test_ordering.py", "test_failover_guard.py",
              "test_compaction.py", "smoke.py", "agentic-probe.py", "agents.py"):
        src = os.path.join(flat, f)
        if os.path.isfile(src):
            os.replace(src, os.path.join(ROOT, f))
    for f in ("catalog.json", "routes.json"):
        dst = os.path.join(ROOT, f)
        if os.path.isfile(os.path.join(flat, f)) and not os.path.isfile(dst):
            os.replace(os.path.join(flat, f), dst)   # virgin-only: never clobber live configs
    if IS_WIN or IS_MAC:
        print(task_cycle("frs-carrier"))
    else:
        print("files swapped - restart the carrier to activate (systemctl --user restart redact-proxy)")
    state_set('["resolved_commit"]', '"%s"' % state_get("fetched_commit", ""))
    state_set('["ref"]', '"%s"' % ref)
    print("The AI proxy was updated - all gates passed. In-flight requests are NOT drained on Windows: a swap interrupts them (schedule at logon or when idle).")
    return 0


def cmd_uninstall(args):
    if IS_WIN:
        for t in ("frs-carrier", "frs-gsb"):
            subprocess.run(["schtasks", "/end", "/tn", t], capture_output=True)
            subprocess.run(["schtasks", "/delete", "/tn", t, "/f"], capture_output=True)
    if IS_MAC:
        for t in ("frs-carrier", "frs-gsb"):
            subprocess.run(["launchctl", "bootout", "%s/%s" % (_gui_domain(), _launch_label(t))],
                           capture_output=True)
        for plist in LAUNCH_PLIST.values():
            pf = os.path.join(HOME, "Library", "LaunchAgents", plist)
            if os.path.isfile(pf):
                os.remove(pf)
    import time as _time
    stamp = str(int(_time.time()))
    if os.path.isfile(ENVF):
        kb = os.path.join(HOME, ".frs-keys-backup-" + stamp)
        import shutil as _sh
        _sh.copy2(ENVF, kb)
        os.chmod(kb, 0o600)
        print("lane keys backed up to %s (values never displayed; delete "
              "the file when you no longer want them)" % kb)
    import shutil
    shutil.rmtree(ROOT, ignore_errors=True)
    if os.path.isfile(ENVF):
        os.remove(ENVF)
    print("stack removed - frs is gone.")
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    cmd = sys.argv[1]
    args = sys.argv[2:]
    if cmd == "status":
        return cmd_status()
    if cmd == "health":
        return cmd_health()
    if cmd == "keys":
        return cmd_keys(args)
    if cmd == "check":
        return cmd_check("--json" in args)
    if cmd == "check-notify":
        return cmd_check_notify()
    if cmd == "update":
        return cmd_update(args)
    if cmd == "uninstall":
        return cmd_uninstall(args)
    print("unknown command:", cmd)
    return 1


if __name__ == "__main__":
    sys.exit(main())
