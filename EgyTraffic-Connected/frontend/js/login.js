import {
  login,
  logout,
  getSession,
} from "./authService.js";

/* ---------- Elements ---------- */

const $ = (id) => document.getElementById(id);

const formView = $("auth-form-view");
const sessionView = $("auth-session-view");
const form = $("login-form");

const emailEl = $("email");
const passwordEl = $("password");

const submitEl = $("submit");
const submitLabel = $("submit-label");
const formError = $("form-error");
const capsHint = $("caps-hint");

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/* ---------- Error messages ---------- */

function showFieldError(input, errorEl, message) {
  if (!input) return;

  if (errorEl) {
    errorEl.textContent = message;
    errorEl.hidden = !message;
  }

  const container = input.closest(".auth-input");

  if (container) {
    container.classList.toggle("is-invalid", Boolean(message));
  }

  input.setAttribute("aria-invalid", message ? "true" : "false");
}

function showFormError(message) {
  if (!formError) return;

  formError.textContent = message;
  formError.hidden = !message;
}

/* ---------- Loading state ---------- */

function setLoading(loading) {
  if (submitEl) {
    submitEl.disabled = loading;
    submitEl.setAttribute("aria-busy", String(loading));
  }

  if (submitLabel) {
    submitLabel.textContent = loading ? "Signing in..." : "Sign in";
  }
}

/* ---------- Validation ---------- */

function validate() {
  const email = emailEl.value.trim();
  const password = passwordEl.value;
  let valid = true;

  if (!email) {
    showFieldError(emailEl, $("email-error"), "Enter your email.");
    valid = false;
  } else if (!EMAIL_PATTERN.test(email)) {
    showFieldError(emailEl, $("email-error"), "Enter a valid email.");
    valid = false;
  } else {
    showFieldError(emailEl, $("email-error"), "");
  }

  if (!password) {
    showFieldError(
      passwordEl,
      $("password-error"),
      "Enter your password."
    );
    valid = false;
  } else {
    showFieldError(passwordEl, $("password-error"), "");
  }

  return valid ? { email, password } : null;
}

/* ---------- Login/session views ---------- */

function renderSession(session) {
  const signedIn = Boolean(session);

  if (formView) formView.hidden = signedIn;
  if (sessionView) sessionView.hidden = !signedIn;

  if (signedIn) {
    const nameEl = $("session-name");
    const sessionEmailEl = $("session-email");

    if (nameEl) {
      nameEl.textContent = session.user?.name || "User";
    }

    if (sessionEmailEl) {
      sessionEmailEl.textContent = session.user?.email || "";
    }
  }
}

/* ---------- Submit login form ---------- */

if (form) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    showFormError("");

    const credentials = validate();

    if (!credentials) {
      const invalidInput = [emailEl, passwordEl].find(
        (input) => input?.getAttribute("aria-invalid") === "true"
      );

      invalidInput?.focus();
      return;
    }

    setLoading(true);

    try {
      const session = await login(credentials);
      renderSession(session);
      window.location.assign("map.html");
    } catch (error) {
      showFormError(
        error.message || "Sign in failed. Please try again."
      );

      passwordEl.select();
    } finally {
      setLoading(false);
    }
  });
}

/* ---------- Clear errors while typing ---------- */

[emailEl, passwordEl].forEach((input) => {
  if (!input) return;

  input.addEventListener("input", () => {
    showFormError("");

    const errorEl = $(`${input.id}-error`);

    if (errorEl && !errorEl.hidden) {
      showFieldError(input, errorEl, "");
    }
  });
});

/* ---------- Caps Lock hint ---------- */

if (passwordEl && capsHint) {
  passwordEl.addEventListener("keyup", (event) => {
    capsHint.hidden = !event.getModifierState("CapsLock");
  });
}

/* ---------- Show/hide password ---------- */

const togglePassword = $("toggle-password");

if (togglePassword && passwordEl) {
  togglePassword.addEventListener("click", (event) => {
    const button = event.currentTarget;
    const show = passwordEl.type === "password";

    passwordEl.type = show ? "text" : "password";
    button.setAttribute("aria-pressed", String(show));
    button.setAttribute(
      "aria-label",
      show ? "Hide password" : "Show password"
    );

    const icon = button.querySelector("i");

    if (icon) {
      icon.className = `fa-solid ${show ? "fa-eye-slash" : "fa-eye"}`;
    }
  });
}

/* ---------- Logout ---------- */

const logoutButton = $("logout");

if (logoutButton) {
  logoutButton.addEventListener("click", () => {
    logout();
    renderSession(null);

    if (passwordEl) passwordEl.value = "";
    emailEl?.focus();
  });
}

/* ---------- Start ---------- */

renderSession(getSession());