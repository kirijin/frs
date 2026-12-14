# frs macOS test run — 15 minutes

You are testing an installer for a local AI-model proxy. It installs
per-user (no admin rights), touches nothing outside your home folder,
and uninstalls cleanly in one command. Your machine must be online.

Do the steps in order. Where a step says "save the output", copy the
whole terminal text into a file — that file is what gets sent back.

## 1. Install (~2 min)

    curl -fsSL frs.cache-node.online | sh 2>&1 | tee install.log

Wait for `== done.` If anything says FAIL, that is a result, not a
failure of the test — keep the log anyway.

## 2. First report (before reboot)

    bash collect.sh pre

This gathers machine facts, service states and health checks into
`frs-test-report-pre.md`. Nothing is modified.

## 3. Reboot the Mac

After it comes back up, do NOT run anything yet.

## 4. Check what survived the reboot

    bash collect.sh post

`frs-test-report-post.md` is written. Then answer two questions by
looking at your screen:

- Did a macOS notification appear (now or any time since login)?
- Do you see anything odd — popups, errors, slowness?

## 5. Optional: gemini-web sign-in (only if you agreed to this)

    ~/.gemini-stealth-bridge/gsb --login

Sign into Google in the browser window that opens. Skip freely if you
changed your mind.

## 6. Uninstall (the clean-exit proof)

    python3 ~/.redact-proxy/frsman.py uninstall | tee uninstall.log
    bash collect.sh after-uninstall

## 7. Send back

Email or share these files:

- install.log
- frs-test-report-pre.md
- frs-test-report-post.md
- uninstall.log
- frs-test-report-after-uninstall.md

Plus one sentence per question: did the notification appear, anything
odd on screen, did the reboot keep everything running.
