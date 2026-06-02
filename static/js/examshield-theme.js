/**
 * ExamShield theme switcher — dark (default) and light.
 * Persists preference in localStorage under examshield-theme.
 */
(function (global) {
  const STORAGE_KEY = "examshield-theme";
  const VALID = new Set(["dark", "light"]);

  function currentTheme() {
    const attr = document.documentElement.getAttribute("data-theme");
    return attr === "light" ? "light" : "dark";
  }

  function applyTheme(theme) {
    const t = VALID.has(theme) ? theme : "dark";
    if (t === "light") {
      document.documentElement.setAttribute("data-theme", "light");
    } else {
      document.documentElement.removeAttribute("data-theme");
    }
    document.documentElement.style.colorScheme = t;
    updateToggleButtons(t);
  }

  function updateToggleButtons(theme) {
    const isLight = theme === "light";
    document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
      const label = isLight ? "Dark mode" : "Light mode";
      btn.setAttribute("aria-label", label);
      btn.setAttribute("title", label);
      const icon = btn.querySelector("[data-theme-icon]");
      if (icon) {
        icon.textContent = isLight ? "🌙" : "☀️";
      }
    });
  }

  function loadSavedTheme() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved === "light") return "light";
    } catch (_e) {
      /* ignore */
    }
    return "dark";
  }

  function initTheme() {
    applyTheme(loadSavedTheme());
    return currentTheme();
  }

  function toggleTheme() {
    const next = currentTheme() === "light" ? "dark" : "light";
    try {
      localStorage.setItem(STORAGE_KEY, next);
    } catch (_e) {
      /* ignore */
    }
    applyTheme(next);
    return next;
  }

  /** Run before paint to avoid flash (inline in <head> duplicates this). */
  function applyEarly() {
    const t = loadSavedTheme();
    if (t === "light") {
      document.documentElement.setAttribute("data-theme", "light");
      document.documentElement.style.colorScheme = "light";
    }
  }

  global.ExamShieldTheme = {
    init: initTheme,
    toggle: toggleTheme,
    apply: applyTheme,
    get: currentTheme,
    applyEarly,
    STORAGE_KEY,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initTheme();
      document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          toggleTheme();
        });
      });
    });
  } else {
    initTheme();
    document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        toggleTheme();
      });
    });
  }
})(window);
