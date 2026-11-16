/* "Enable notifications" button + subscription sync.
   Add data-push-audience="staff" on <body> for the staff panel. */
(function () {
  "use strict";

  var btn = document.getElementById("pushToggle");
  var audience = document.body.getAttribute("data-push-audience") || "";
  var supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  function csrf() {
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    var el = document.querySelector("[name=csrfmiddlewaretoken]");
    return el ? el.value : "";
  }

  function post(url, payload) {
    var headers = { "Content-Type": "application/json", "X-CSRFToken": csrf() };
    if (audience) headers["X-Push-Audience"] = audience;
    return fetch(url, { method: "POST", credentials: "same-origin", headers: headers, body: JSON.stringify(payload), keepalive: true });
  }

  function keyToBytes(b64) {
    var pad = "=".repeat((4 - (b64.length % 4)) % 4);
    var raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  // Shown when something fails, so the real reason is visible on the phone.
  function diag() {
    var standalone = window.matchMedia && window.matchMedia("(display-mode: standalone)").matches;
    return "permission=" + Notification.permission +
      ", https=" + window.isSecureContext +
      ", serviceWorker=" + ("serviceWorker" in navigator) +
      ", push=" + ("PushManager" in window) +
      ", installedApp=" + !!standalone;
  }

  function setUi(state, text) {
    if (!btn) return;
    btn.setAttribute("data-state", state);
    btn.textContent = text;
    btn.disabled = state === "busy";
    btn.hidden = state === "hidden";
  }

  function getRegistration() {
    return navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(function () {
      return navigator.serviceWorker.ready;
    });
  }

  function subscribe(reg, publicKey) {
    return reg.pushManager.getSubscription().then(function (existing) {
      return existing || reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: keyToBytes(publicKey)
      });
    });
  }

  function sendToServer(sub) {
    return post("/push/subscribe/", sub.toJSON()).then(function (r) { return r.ok; });
  }

  function loadKey() {
    return fetch("/push/public-key/", { credentials: "same-origin" }).then(function (r) { return r.json(); });
  }

  // Called when the person taps the button.
  function enable() {
    setUi("busy", "Enabling…");
    loadKey().then(function (cfg) {
      if (!cfg.enabled) throw new Error("not-configured");
      return Notification.requestPermission().then(function (perm) {
        if (perm === "denied") throw new Error("denied");
        if (perm !== "granted") throw new Error("dismissed");   // prompt closed without choosing
        return getRegistration();
      }).then(function (reg) { return subscribe(reg, cfg.publicKey); })
        .then(sendToServer)
        .then(function (ok) { if (!ok) throw new Error("server"); setUi("on", "🔔 Notifications on"); });
    }).catch(function (err) {
      if (err.message === "denied") setUi("blocked", "🔕 Blocked in browser settings");
      else if (err.message === "not-configured") setUi("hidden", "");
      else {
        setUi("off", "🔔 Enable notifications");
        if (err.message !== "dismissed") alert("Could not enable notifications (" + err.message + ").\n" + diag());
      }
    });
  }

  function disable() {
    setUi("busy", "Turning off…");
    getRegistration().then(function (reg) { return reg.pushManager.getSubscription(); }).then(function (sub) {
      if (!sub) return;
      var endpoint = sub.endpoint;
      return post("/push/unsubscribe/", { endpoint: endpoint }).then(function () { return sub.unsubscribe(); });
    }).then(function () { setUi("off", "🔔 Enable notifications"); })
      .catch(function () { setUi("on", "🔔 Notifications on"); });
  }

  // Before logout: detach this phone from the account that is leaving, so the
  // next person who logs in on a shared phone never receives it.
  function wireLogout() {
    document.querySelectorAll("form[action$='/logout/']").forEach(function (form) {
      form.addEventListener("submit", function (e) {
        if (form.__pushDone) return;
        e.preventDefault();
        var finish = function () { form.__pushDone = true; form.submit(); };
        var timer = setTimeout(finish, 1500);
        navigator.serviceWorker.getRegistration("/").then(function (reg) {
          return reg && reg.pushManager.getSubscription();
        }).then(function (sub) {
          return sub ? post("/push/unsubscribe/", { endpoint: sub.endpoint }) : null;
        }).catch(function () {}).then(function () { clearTimeout(timer); finish(); });
      });
    });
  }

  function init() {
    if (!btn) return;
    if (!supported) { setUi("hidden", ""); return; }   // e.g. iPhone Safari outside the home screen

    wireLogout();

    if (Notification.permission === "denied") { setUi("blocked", "🔕 Blocked in browser settings"); return; }

    loadKey().then(function (cfg) {
      if (!cfg.enabled) { setUi("hidden", ""); return; }
      if (Notification.permission !== "granted") { setUi("off", "🔔 Enable notifications"); return; }
      // Already allowed: make sure the server knows this phone for the CURRENT login.
      return getRegistration().then(function (reg) { return subscribe(reg, cfg.publicKey); })
        .then(sendToServer)
        .then(function (ok) { setUi(ok ? "on" : "off", ok ? "🔔 Notifications on" : "🔔 Enable notifications"); });
    }).catch(function () { setUi("off", "🔔 Enable notifications"); });

    btn.addEventListener("click", function () {
      var state = btn.getAttribute("data-state");
      if (state === "on") disable();
      else if (state === "off") enable();
      else if (state === "blocked") alert(
        "The browser reports notifications as blocked for this site.\n\n" + diag() + "\n\n" +
        "Check: (1) Android Settings > Apps > Chrome > Notifications is ON (and the 'Sites' category), " +
        "(2) this is not an Incognito tab, (3) the site is opened in Chrome itself, not inside WhatsApp/Instagram.");
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
