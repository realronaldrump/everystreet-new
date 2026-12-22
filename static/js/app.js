import { initNavigation } from "./modules/core/navigation.js";
import { ensureRouteModule } from "./modules/core/route-loader.js";
import store from "./modules/core/store.js";
import { startTripProcessingMonitor } from "./modules/trip-processing-monitor.js";
import "./modules/ui/ui-init.js";
import "./modules/ui/loading-manager.js";
import "./modules/ui/notifications.js";
import "./modules/ui/notification-bell.js";
import "./modules/ui/confirmation-dialog.js";
import "./modules/ui/global-job-tracker.js";
import "./modules/ui/site-index.js";

function markAppReady() {
  if (store.appReady) {
    return;
  }
  store.appReady = true;
  document.dispatchEvent(new CustomEvent("appReady"));
}

const start = async () => {
  store.init(window.location.href);
  try {
    await initNavigation();
  } catch (error) {
    console.warn("Navigation init failed; continuing without SPA transitions.", error);
    try {
      await ensureRouteModule(window.location.pathname);
    } catch (routeError) {
      console.error("Page module failed to load", routeError);
      const message = document.createElement("p");
      message.className = "alert alert-danger";
      message.setAttribute("role", "alert");
      message.textContent = "This page could not finish loading. Reload the page to try again.";
      document.getElementById("route-content")?.prepend(message);
    }
  }
  markAppReady();
  startTripProcessingMonitor();
};

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", start);
} else {
  start();
}
