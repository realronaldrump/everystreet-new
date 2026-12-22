const HISTORY_STORAGE_KEY = "es_notification_history";
const HISTORY_MAX = 50;

class NotificationHistory {
  constructor() {
    this._listeners = [];
  }

  _load() {
    try {
      return JSON.parse(localStorage.getItem(HISTORY_STORAGE_KEY) || "[]");
    } catch {
      return [];
    }
  }

  _save(items) {
    try {
      localStorage.setItem(HISTORY_STORAGE_KEY, JSON.stringify(items));
    } catch {
      /* storage full — ignore */
    }
    this._listeners.forEach((fn) => fn(items));
  }

  add(message, type) {
    const items = this._load();
    const entry = {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      message,
      type: type === "danger" ? "error" : type,
      timestamp: Date.now(),
      read: false,
    };
    items.unshift(entry);
    this._save(items.slice(0, HISTORY_MAX));
    return entry;
  }

  getAll() {
    return this._load();
  }

  /** Unread problems. Confirmations were already seen as they happened. */
  unreadCount() {
    return this._load().filter(
      ({ read, type }) => !read && (type === "warning" || type === "error")
    ).length;
  }

  markAllRead() {
    const items = this._load().map((n) => ({ ...n, read: true }));
    this._save(items);
  }

  remove(id) {
    const items = this._load().filter((n) => n.id !== id);
    this._save(items);
  }

  clearAll() {
    this._save([]);
  }

  onChange(fn) {
    this._listeners.push(fn);
  }
}

const notificationHistory = new NotificationHistory();

class NotificationManager {
  constructor(config = {}) {
    this.config = {
      position: config.position || "top-end",
      containerClass: config.containerClass || "notification-container",
      defaultDuration: config.defaultDuration || 5000,
      maxNotifications: config.maxNotifications || 5,
      animations: config.animations !== false,
    };

    this.notifications = [];
    this.container = this._getOrCreateContainer();
  }

  _getOrCreateContainer() {
    if (typeof document === "undefined" || !document.body) {
      return null;
    }

    let container = document.querySelector(`.${this.config.containerClass}`);

    if (!container) {
      container = document.createElement("div");
      container.className = `${this.config.containerClass} position-fixed top-0 end-0 p-3`;
      container.setAttribute("aria-live", "polite");
      document.body.appendChild(container);
    }

    return container;
  }

  show(message, type = "info", duration = this.config.defaultDuration) {
    if (!this.container || typeof document === "undefined") {
      return null;
    }

    notificationHistory.add(message, type);

    const typeClass = type === "danger" ? "error" : type;
    const iconMap = {
      success: "fa-check-circle",
      error: "fa-exclamation-triangle",
      warning: "fa-exclamation-circle",
      info: "fa-info-circle",
    };
    const iconName = iconMap[typeClass] || iconMap.info;
    const iconMarkup =
      typeClass === "success"
        ? '<span class="notification-check" aria-hidden="true"></span>'
        : `<i class="fas ${iconName}" aria-hidden="true"></i>`;

    const notification = document.createElement("div");
    notification.className = `notification notification-${typeClass}`;
    notification.role = "alert";
    notification.innerHTML = `
      <div class="notification-icon">${iconMarkup}</div>
      <div class="notification-content">
        <div class="notification-message">${message}</div>
      </div>
      <button type="button" class="notification-close" aria-label="Close notification">
        <i class="fas fa-times" aria-hidden="true"></i>
      </button>
    `;

    this.container.appendChild(notification);
    requestAnimationFrame(() => notification.classList.add("show"));

    this.notifications.push(notification);
    this._trimNotifications();

    const timeout = setTimeout(() => {
      this._removeNotification(notification);
    }, duration);

    const closeButton = notification.querySelector(".notification-close");
    if (closeButton) {
      closeButton.addEventListener("click", () => {
        clearTimeout(timeout);
        this._removeNotification(notification);
      });
    }

    return notification;
  }

  _removeNotification(notification) {
    if (!notification || !notification.parentNode) {
      return;
    }

    if (this.config.animations) {
      notification.classList.remove("show");
      setTimeout(() => {
        if (notification.parentNode) {
          notification.parentNode.removeChild(notification);
        }
        this.notifications = this.notifications.filter((n) => n !== notification);
      }, 150);
    } else {
      notification.parentNode.removeChild(notification);
      this.notifications = this.notifications.filter((n) => n !== notification);
    }
  }

  _trimNotifications() {
    if (this.notifications.length <= this.config.maxNotifications) {
      return;
    }

    const excess = this.notifications.length - this.config.maxNotifications;
    for (let i = 0; i < excess; i++) {
      const oldest = this.notifications.shift();
      if (oldest?.parentNode) {
        oldest.parentNode.removeChild(oldest);
      }
    }
  }

  clearAll() {
    [...this.notifications].forEach((notification) => {
      this._removeNotification(notification);
    });
  }
}

const notificationManager = new NotificationManager();

const notify = {
  show: (message, type = "info", duration) =>
    notificationManager.show(message, type, duration),
  success: (message, duration) =>
    notificationManager.show(message, "success", duration),
  warning: (message, duration) =>
    notificationManager.show(message, "warning", duration),
  error: (message, duration) => notificationManager.show(message, "danger", duration),
  info: (message, duration) => notificationManager.show(message, "info", duration),
};

export { notificationManager, notificationHistory, notify };
export default notificationManager;
