// ==========================================================================
// Shared app shell: builds the sidebar + topbar on every page.
// ==========================================================================

import { escapeHtml } from "./utils.js";
import { getSession, logout } from "./authService.js";

const NAV_ITEMS = [
  { page: "map", label: "Live Map", href: "map.html", icon: "fa-map-location-dot" },
  { page: "monitor", label: "Live Monitor", href: "index.html", icon: "fa-display" },
  { page: "dashboard", label: "Dashboard", href: "dashboard.html", icon: "fa-gauge-high" },
];

function renderSidebar(activePage) {
  const sidebar = document.getElementById("sidebar");
  if (!sidebar) return;

  const session = getSession();
  const userName = session?.user?.name ?? "Guest";
  const userEmail = session?.user?.email ?? "";
  const initial = userName.trim().charAt(0).toUpperCase() || "?";

  const links = NAV_ITEMS.map((item) => {
    const current = item.page === activePage ? ' aria-current="page"' : "";
    return `
      <li>
        <a class="nav__link" href="${item.href}"${current}>
          <i class="fa-solid ${item.icon}" aria-hidden="true"></i>
          <span>${item.label}</span>
        </a>
      </li>`;
  }).join("");

  sidebar.innerHTML = `
    <div class="brand">
      <div class="brand__logo"><i class="fa-solid fa-traffic-light" aria-hidden="true"></i></div>
      <div>
        <div class="brand__name">EgyTraffic AI</div>
        <div class="brand__sub">Traffic Control Center</div>
      </div>
    </div>
    <nav aria-label="Main navigation">
      <ul class="nav">${links}</ul>
    </nav>
    <div class="sidebar__footer">
      <div class="user-chip">
        <div class="user-chip__avatar" aria-hidden="true">${escapeHtml(initial)}</div>
        <div class="user-chip__info">
          <div class="user-chip__name">${escapeHtml(userName)}</div>
          <div class="user-chip__email">${escapeHtml(userEmail)}</div>
        </div>
      </div>
      <button class="nav__link nav__logout" id="logout-btn" type="button">
        <i class="fa-solid fa-right-from-bracket" aria-hidden="true"></i>
        <span>Sign out</span>
      </button>
      <p class="sidebar__note">Connected to live traffic backend.</p>
    </div>`;

  document.getElementById("logout-btn")?.addEventListener("click", () => {
    logout();
    window.location.replace("login.html");
  });
}

function renderTopbar(title, subtitle) {
  const topbar = document.getElementById("topbar");
  if (!topbar) return;

  topbar.innerHTML = `
    <button class="topbar__menu" id="menu-toggle" type="button"
            aria-label="Open navigation" aria-expanded="false">
      <i class="fa-solid fa-bars" aria-hidden="true"></i>
    </button>
    <div>
      <h1 class="topbar__title">${escapeHtml(title)}</h1>
      <p class="topbar__subtitle">${escapeHtml(subtitle)}</p>
    </div>
    <div class="topbar__spacer"></div>
    <span class="sim-badge" id="topbar-live-badge" title="Backend & AI connection status">
      <i class="fa-solid fa-tower-broadcast" aria-hidden="true"></i>
      <span id="topbar-live-text">Live Backend</span>
    </span>
    <span class="clock" id="clock" title="Cairo time"></span>`;
}

function initSidebarToggle() {
  const app = document.querySelector(".app");
  const toggle = document.getElementById("menu-toggle");
  if (!app || !toggle) return;

  const backdrop = document.createElement("div");
  backdrop.className = "sidebar-backdrop";
  app.appendChild(backdrop);

  const setOpen = (open) => {
    app.classList.toggle("sidebar-open", open);
    toggle.setAttribute("aria-expanded", String(open));
  };

  toggle.addEventListener("click", () => setOpen(!app.classList.contains("sidebar-open")));
  backdrop.addEventListener("click", () => setOpen(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setOpen(false);
  });
}

function startClock() {
  const el = document.getElementById("clock");
  if (!el) return;

  const formatter = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Africa/Cairo",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: true,
  });
  const tick = () => {
    el.textContent = formatter.format(new Date());
  };
  tick();
  setInterval(tick, 1000);
}

function initShell() {
  const { page = "", title = "EgyTraffic AI", subtitle = "" } = document.body.dataset;
  renderSidebar(page);
  renderTopbar(title, subtitle);
  initSidebarToggle();
  startClock();
}

initShell();
