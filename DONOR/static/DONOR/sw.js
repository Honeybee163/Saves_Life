/* Blood Connect service worker - shows push notifications.
   Served from /sw.js (see views/push.py) so it can cover the whole site. */

self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (event) { event.waitUntil(self.clients.claim()); });

self.addEventListener("push", function (event) {
  var data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) {}

  var title = data.title || "Blood Connect";
  var options = {
    body: data.body || "",
    icon: "/static/DONOR/apple-touch-icon.png",
    badge: "/static/DONOR/apple-touch-icon.png",
    tag: data.tag || "blood-connect",
    renotify: true,
    requireInteraction: !!data.urgent,   // critical requests stay until tapped
    vibrate: data.urgent ? [300, 100, 300, 100, 300] : [150],
    data: { url: data.url || "/" }
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  var target = new URL((event.notification.data && event.notification.data.url) || "/", self.location.origin).href;

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
      for (var i = 0; i < list.length; i++) {
        if (list[i].url === target && "focus" in list[i]) return list[i].focus();
      }
      for (var j = 0; j < list.length; j++) {
        if ("navigate" in list[j]) return list[j].navigate(target).then(function (c) { return c && c.focus(); });
      }
      return self.clients.openWindow(target);
    })
  );
});
