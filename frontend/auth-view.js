import { api, saveToken } from "./api.js";
import { icon } from "./icons.js";
import { escapeHtml } from "./utils.js";

const PASSWORD_HELP =
  "Use at least 8 characters, including at least one letter and one number.";

export function mountAuth(root, notice, onAuthenticated, resetToken = null) {
  let mode = resetToken ? "reset" : "login";
  let authNotice = notice;

  function render() {
    const registering = mode === "register";
    const forgotPassword = mode === "forgot";
    const resettingPassword = mode === "reset";
    const isLogin = mode === "login";
    const title = registering
      ? "Create your account"
      : (forgotPassword
        ? "Forgot password"
        : (resettingPassword ? "Choose a new password" : "Welcome back"));
    const subtitle = registering
      ? "A calmer space to keep every conversation close."
      : (forgotPassword
        ? "Enter the email address linked to your account."
        : (resettingPassword
          ? "Your new password will replace the old one."
          : "Sign in and pick up right where you left off."));
    const passwordMarkup = `
      <label for="auth-password">${resettingPassword ? "New password" : "Password"}</label>
      <div class="auth-input-wrap">
        ${icon("lock", "auth-field-symbol")}
        <input id="auth-password" name="${resettingPassword ? "new_password" : "password"}"
          type="password" autocomplete="${isLogin ? "current-password" : "new-password"}"
          minlength="${isLogin ? "1" : "8"}" maxlength="128" required
          aria-describedby="password-error${isLogin ? "" : " password-help"}">
        <button class="password-toggle" type="button" data-password-toggle="auth-password"
          aria-label="Show password" title="Show password">${icon("eye")}</button>
      </div>
      <small class="field-error" id="password-error" aria-live="polite"></small>
      ${isLogin ? "" : `<small class="field-help" id="password-help">${PASSWORD_HELP}</small>`}`;

    root.innerHTML = `
      <main class="auth-page">
        <section class="auth-frame">
          <aside class="auth-showcase" aria-label="Global Messenger">
            <a class="auth-brand" href="#" aria-label="Global Messenger">
              <span class="brand-mark" aria-hidden="true">G</span>
              <span>Global Messenger</span>
            </a>
            <div class="auth-showcase-copy">
              <p class="auth-kicker">A LITTLE CLOSER, EVERY DAY</p>
              <h2>Make room for<br><span>better conversations.</span></h2>
              <p>A thoughtful space for the people and moments that matter.</p>
            </div>
            <div class="auth-visual" aria-hidden="true">
              <span class="auth-visual-orbit orbit-a"></span>
              <span class="auth-visual-orbit orbit-b"></span>
              <span class="auth-visual-glow"></span>
              <span class="auth-visual-core">${icon("messages")}</span>
              <span class="auth-visual-accent accent-a">${icon("sparkles")}</span>
              <span class="auth-visual-accent accent-b">${icon("user")}</span>
            </div>
            <p class="auth-showcase-foot">Private conversations. A more personal kind of connection.</p>
          </aside>
          <section class="auth-panel" aria-labelledby="auth-title">
            <div class="auth-card">
              <a class="auth-mobile-brand" href="#" aria-label="Global Messenger">
                <span class="brand-mark" aria-hidden="true">G</span>
                <span>Global Messenger</span>
              </a>
              <p class="eyebrow">${registering ? "GET STARTED" : (isLogin ? "WELCOME BACK" : "ACCOUNT SUPPORT")}</p>
              <h1 id="auth-title">${title}</h1>
              <p class="auth-subtitle">${subtitle}</p>
              ${authNotice ? `<p class="auth-notice" role="status">${escapeHtml(authNotice)}</p>` : ""}
              <p class="form-error auth-form-error" id="auth-error" role="alert"></p>
              <form id="auth-form" novalidate>
                ${registering ? `
                  <label for="auth-first-name">First name</label>
                  <div class="auth-input-wrap">
                    ${icon("user", "auth-field-symbol")}
                    <input id="auth-first-name" name="first_name" autocomplete="given-name"
                      minlength="1" maxlength="100" required placeholder="First name"
                      aria-describedby="first-name-error">
                  </div>
                  <small class="field-error" id="first-name-error" aria-live="polite"></small>
                  <label for="auth-last-name">Last name</label>
                  <div class="auth-input-wrap">
                    ${icon("user", "auth-field-symbol")}
                    <input id="auth-last-name" name="last_name" autocomplete="family-name"
                      minlength="1" maxlength="100" required placeholder="Last name"
                      aria-describedby="last-name-error">
                  </div>
                  <small class="field-error" id="last-name-error" aria-live="polite"></small>
                  <label for="auth-username">Username</label>
                  <div class="auth-input-wrap">
                    ${icon("user", "auth-field-symbol")}
                    <input id="auth-username" name="username" autocomplete="username"
                      minlength="3" maxlength="20" required placeholder="Choose a username"
                      aria-describedby="username-error username-help">
                  </div>
                  <small class="field-error" id="username-error" aria-live="polite"></small>
                  <small class="field-help" id="username-help">
                    3-20 characters; letters, numbers, and underscores only.
                  </small>
                  <label for="auth-email">Email address</label>
                  <div class="auth-input-wrap">
                    ${icon("mail", "auth-field-symbol")}
                    <input id="auth-email" name="email" type="email"
                      autocomplete="email" maxlength="254" required placeholder="you@example.com"
                      aria-describedby="email-error">
                  </div>
                  <small class="field-error" id="email-error" aria-live="polite"></small>
                ` : ""}
                ${forgotPassword ? `
                  <label for="auth-email">Email address</label>
                  <div class="auth-input-wrap">
                    ${icon("mail", "auth-field-symbol")}
                    <input id="auth-email" name="email" type="email"
                      autocomplete="email" maxlength="254" required placeholder="you@example.com"
                      aria-describedby="email-error">
                  </div>
                  <small class="field-error" id="email-error" aria-live="polite"></small>
                ` : ""}
                ${isLogin ? `
                  <label for="auth-identifier">Username or email</label>
                  <div class="auth-input-wrap">
                    ${icon("user", "auth-field-symbol")}
                    <input id="auth-identifier" name="identifier"
                      autocomplete="username" maxlength="254" required
                      placeholder="Your username or email" aria-describedby="identifier-error">
                  </div>
                  <small class="field-error" id="identifier-error" aria-live="polite"></small>
                ` : ""}
                ${registering || isLogin || resettingPassword ? passwordMarkup : ""}
                ${resettingPassword || registering ? `
                  <label for="auth-confirm-password">${resettingPassword ? "Confirm new password" : "Confirm password"}</label>
                  <div class="auth-input-wrap">
                    ${icon("lock", "auth-field-symbol")}
                    <input id="auth-confirm-password" name="confirm_password" type="password"
                      autocomplete="new-password" maxlength="128" required
                      placeholder="Re-enter your new password"
                      aria-describedby="confirm-password-error">
                    <button class="password-toggle" type="button"
                      data-password-toggle="auth-confirm-password"
                      aria-label="Show password" title="Show password">${icon("eye")}</button>
                  </div>
                  <small class="field-error" id="confirm-password-error"
                    aria-live="polite"></small>
                ` : ""}
                <button class="button button-primary auth-submit" type="submit">
                  <span class="auth-submit-label">${registering
                    ? "Create account"
                    : (forgotPassword
                      ? "Send reset link"
                      : (resettingPassword ? "Reset password" : "Sign in"))}</span>
                  <span class="auth-spinner" aria-hidden="true"></span>
                </button>
              </form>
              ${isLogin ? `
                <p class="auth-switch auth-forgot">
                  <button class="text-button" id="forgot-password" type="button">
                    Forgot password?
                  </button>
                </p>
                <p class="auth-switch auth-switch-bottom">
                  New to Global Messenger?
                  <button class="text-button" id="auth-switch" type="button">
                    Create account
                  </button>
                </p>
              ` : (registering ? `
                <p class="auth-switch auth-switch-bottom">
                  Already have an account?
                  <button class="text-button" id="auth-switch" type="button">Sign in</button>
                </p>
              ` : `
                <p class="auth-switch auth-switch-bottom">
                  <button class="text-button" id="back-to-login" type="button">
                    Back to sign in
                  </button>
                </p>
              `)}
              <p class="auth-security-note">${icon("lock", "auth-security-icon")}
                Your account is protected with secure sign-in.
              </p>
            </div>
          </section>
        </section>
      </main>`;

    const form = root.querySelector("#auth-form");
    const error = root.querySelector("#auth-error");
    root.querySelector("#auth-switch")?.addEventListener("click", () => {
      mode = registering ? "login" : "register";
      authNotice = "";
      render();
    });
    root.querySelector("#forgot-password")?.addEventListener("click", () => {
      mode = "forgot";
      authNotice = "";
      render();
    });
    root.querySelector("#back-to-login")?.addEventListener("click", () => {
      mode = "login";
      authNotice = "";
      render();
    });
    root.querySelectorAll("[data-password-toggle]").forEach((button) => {
      button.addEventListener("click", () => {
        const password = root.querySelector(`#${button.dataset.passwordToggle}`);
        const showing = password.type === "password";
        password.type = showing ? "text" : "password";
        button.setAttribute("aria-label", showing ? "Hide password" : "Show password");
        button.title = showing ? "Hide password" : "Show password";
        button.innerHTML = icon(showing ? "eyeOff" : "eye");
      });
    });

    const fieldValidators = {
      "auth-first-name": (input) => input.value.trim()
        ? ""
        : "Enter your first name.",
      "auth-last-name": (input) => input.value.trim()
        ? ""
        : "Enter your last name.",
      "auth-username": (input) => {
        if (!input.value) {
          return "Enter a username.";
        }
        return /^[A-Za-z0-9_]{3,20}$/.test(input.value)
          ? ""
          : "Use 3-20 letters, numbers, or underscores.";
      },
      "auth-email": (input) => {
        if (!input.value.trim()) {
          return "Enter your email address.";
        }
        return input.checkValidity() ? "" : "Enter a valid email address.";
      },
      "auth-password": (input) => {
        if (!input.value) {
          return "Enter a password.";
        }
        if (isLogin) {
          return "";
        }
        if (input.value.length < 8) {
          return "Use at least 8 characters.";
        }
        if (!/[A-Za-z]/.test(input.value) || !/[0-9]/.test(input.value)) {
          return "Include at least one letter and one number.";
        }
        return "";
      },
      "auth-identifier": (input) => input.value.trim()
        ? ""
        : "Enter your username or email.",
      "auth-confirm-password": (input) => {
        if (!input.value) {
          return resettingPassword
            ? "Confirm your new password."
            : "Confirm your password.";
        }
        return input.value === root.querySelector("#auth-password").value
          ? ""
          : "Passwords do not match.";
      },
    };

    function validateField(input, showEmpty = false) {
      const validator = fieldValidators[input.id];
      const errorElement = root.querySelector(`#${input.id.replace("auth-", "")}-error`)
        || root.querySelector(`#${input.id === "auth-confirm-password"
          ? "confirm-password-error"
          : "password-error"}`);
      if (!validator || !errorElement) {
        return true;
      }
      const message = !input.value && !showEmpty ? "" : validator(input);
      errorElement.textContent = message;
      input.setAttribute("aria-invalid", String(Boolean(message)));
      return !message;
    }

    const inputs = [...form.querySelectorAll("input")];
    inputs.forEach((input) => {
      input.addEventListener("input", () => {
        error.textContent = "";
        validateField(input);
        if (input.id === "auth-password") {
          const confirmation = root.querySelector("#auth-confirm-password");
          if (confirmation?.value) {
            validateField(confirmation, true);
          }
        }
      });
      input.addEventListener("blur", () => validateField(input, true));
    });

    if (registering) {
      let availabilityTimer = null;
      const checkAvailability = () => {
        clearTimeout(availabilityTimer);
        availabilityTimer = setTimeout(async () => {
          const username = root.querySelector("#auth-username");
          const email = root.querySelector("#auth-email");
          if (username && validateField(username, false) && username.value) {
            try {
              const result = await api(
                `/api/v1/check-username/${encodeURIComponent(username.value)}`
              );
              root.querySelector("#username-error").textContent =
                result.available ? "" : "That username is already in use.";
            } catch {
              // Keep submit-time validation as the fallback.
            }
          }
          if (email && validateField(email, false) && email.value) {
            try {
              const result = await api(
                `/api/v1/check-email/${encodeURIComponent(email.value.trim())}`
              );
              root.querySelector("#email-error").textContent =
                result.available ? "" : "That email address is already registered.";
            } catch {
              // Keep submit-time validation as the fallback.
            }
          }
        }, 350);
      };
      root.querySelector("#auth-username")?.addEventListener("input", checkAvailability);
      root.querySelector("#auth-email")?.addEventListener("input", checkAvailability);
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const valid = inputs.map((input) => validateField(input, true))
        .every(Boolean);
      if (!valid) {
        error.textContent = "Please correct the highlighted fields.";
        return;
      }

      const submit = form.querySelector('[type="submit"]');
      submit.disabled = true;
      submit.setAttribute("aria-busy", "true");
      submit.querySelector(".auth-submit-label").textContent = registering
        ? "Creating account…"
        : (forgotPassword
          ? "Sending link…"
          : (resettingPassword ? "Updating password…" : "Signing in…"));
      error.textContent = "";
      const formData = new FormData(form);
      try {
        if (registering) {
          await api("/auth/register", {
            method: "POST",
            body: {
              first_name: formData.get("first_name"),
              last_name: formData.get("last_name"),
              username: formData.get("username"),
              email: formData.get("email"),
              password: formData.get("password"),
              confirm_password: formData.get("confirm_password"),
            },
          });
          mode = "login";
          authNotice = "Account created. Sign in with your new credentials.";
          render();
          const identifier = root.querySelector("#auth-identifier");
          if (identifier) {
            identifier.value = formData.get("email");
          }
          return;
        }

        if (forgotPassword) {
          const result = await api("/auth/forgot-password", {
            method: "POST",
            body: { email: formData.get("email") },
          });
          mode = "login";
          authNotice = result.message;
          render();
          return;
        }

        if (resettingPassword) {
          await api("/auth/reset-password", {
            method: "POST",
            body: {
              token: resetToken,
              new_password: formData.get("new_password"),
            },
          });
          mode = "login";
          authNotice = "Password reset. Sign in with your new password.";
          render();
          return;
        }

        const token = await api("/auth/login", {
          method: "POST",
          body: {
            identifier: formData.get("identifier"),
            password: formData.get("password"),
          },
        });
        saveToken(token.access_token);
        await onAuthenticated();
      } catch (requestError) {
        const message = String(requestError.message || "");
        if (registering && message.toLowerCase().includes("username")) {
          root.querySelector("#username-error").textContent = message;
          error.textContent = "";
        } else if (registering && message.toLowerCase().includes("email")) {
          root.querySelector("#email-error").textContent = message;
          error.textContent = "";
        } else {
          error.textContent = message || "Something went wrong. Please try again.";
        }
      } finally {
        if (submit.isConnected) {
          submit.disabled = false;
          submit.removeAttribute("aria-busy");
          submit.querySelector(".auth-submit-label").textContent = registering
            ? "Create account"
            : (forgotPassword
              ? "Send reset link"
              : (resettingPassword ? "Reset password" : "Sign in"));
        }
      }
    });
  }

  render();
}
