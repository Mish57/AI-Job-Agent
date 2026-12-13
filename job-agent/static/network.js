"use strict";

(() => {
  const personal = byId("personal-network");
  const backendExit = byId("backend-exit");
  const tor = byId("personal-tor");
  const startup = byId("personal-autostart");
  let editing = false;
  let pending = false;

  function describe(state) {
    const mode = state.tor ? "Tor required" : "Direct mode";
    const service = "Local Tor service " + state.service;
    const auto = state.autostart ? "Automatic startup on" : "Automatic startup off";
    const verification = state.checking ? "Checking…" : !state.tor ? "Verification off"
      : state.verified ? "Tor exit verified" : "Unverified. Check the Tor service on 127.0.0.1 port 9050. Requests blocked.";
    return [mode, service, auto, verification].join(" · ");
  }

  async function backend() {
    try {
      const state = await request("/api/network");
      byId("backend-network").textContent = describe(state);
      if (backendExit) backendExit.hidden = !state.tor;
      setTimeout(backend, state.checking ? 2000 : 15000);
    } catch {
      byId("backend-network").textContent = "Backend network status unavailable.";
      setTimeout(backend, 15000);
    }
  }
  backend();
  if (backendExit) backendExit.onclick = async () => {
    backendExit.disabled = true;
    try {
      const result = await request("/api/network/exit", "POST", {});
      byId("backend-ip").textContent = "Verified Tor check IP · " + result.ip;
    } catch (error) {
      byId("backend-ip").textContent = error.message;
    } finally {
      backendExit.disabled = false;
    }
  };

  if (!personal) return;
  const note = byId("network-note");
  const controls = byId("network-controls");
  controls.onchange = () => { editing = true; };
  async function update(action) {
    if (pending || typeof window.jobAgentPrivacy !== "function") return;
    pending = true;
    try {
      const command = action === "save" ? {action, tor: tor.checked, autostart: startup.checked} : {action};
      const state = await window.jobAgentPrivacy(csrfToken, command);
      if (state.error) {
        personal.textContent = state.error;
        return;
      }
      if (action === "exit") {
        note.textContent = state.ip ? "Verified Tor check IP · " + state.ip : "No verified Tor exit available.";
        return;
      }
      if (action === "save") {
        editing = false;
        note.textContent = "Settings saved for this account on this PC.";
      }
      controls.hidden = false;
      const blocked = String(state.tor && !state.verified);
      if (desktopStatus.dataset.torBlocked !== blocked) {
        desktopStatus.dataset.torBlocked = blocked;
        renderControls();
      }
      if (!editing) {
        tor.checked = state.tor;
        startup.checked = state.autostart;
      }
      personal.textContent = describe(state);
      for (const input of controls.querySelectorAll("input,button")) input.disabled = Boolean(state.busy);
      byId("personal-exit").disabled = byId("verify-network").disabled = state.busy || !state.tor || state.checking;
    } catch {
      personal.textContent = "Reconnect the companion to check this computer.";
    } finally {
      pending = false;
    }
  }
  byId("save-network").onclick = () => update("save");
  byId("verify-network").onclick = () => update("verify");
  byId("personal-exit").onclick = () => update("exit");
  update("status");
  setInterval(() => update("status"), 1500);
})();
