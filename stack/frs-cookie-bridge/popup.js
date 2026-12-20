const PORT = 8765;
document.getElementById("send").onclick = async () => {
  const st = document.getElementById("st");
  st.textContent = "reading cookies...";
  try {
    const cookies = await chrome.cookies.getAll({ domain: "google.com" });
    const useful = cookies.filter(c => c.name && c.value);
    if (!useful.length) { st.textContent = "no google.com cookies in this profile — sign in to gemini.google.com first"; return; }
    const payload = useful.map(c => ({ name: c.name, value: c.value, domain: c.domain, path: c.path, secure: c.secure, httpOnly: c.httpOnly, expirationDate: c.expirationDate }));
    const r = await fetch(`http://127.0.0.1:${PORT}/`, { method: "POST", headers: { "content-type": "application/json", "x-frs-bridge": "1" }, body: JSON.stringify(payload) });
    st.textContent = r.ok ? `sent ${payload.length} cookies — check frs` : `frs listener replied ${r.status}`;
  } catch (e) { st.textContent = "cannot reach frs on 127.0.0.1:" + PORT + " — is `frs cookie --bridge` running?"; }
};
