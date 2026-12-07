import { api, saveToken } from "./api.js";
import { escapeHtml } from "./utils.js";

export function mountAuth(root, notice, onAuthenticated) {
  let mode = "login";

  function render() {
    const registering = mode === "register";
    root.innerHTML = `
      <main class="auth-page">
        <section class="auth-card">
          <div class="brand-mark">G</div>
          <p class="eyebrow">GLOBAL MESSENGER</p>
          <h1>${registering ? "Create your account" : "Welcome back"}</h1>
          <p class="auth-subtitle">
            ${registering
              ? "A calmer space to keep every conversation close."
              : "Sign in and pick up right where you left off."}
          </p>
          ${notice ? `<p class="auth-notice">${escapeHtml(notice)}</p>` : ""}
          <p class="form-error" id="auth-error" role="alert"></p>
          <form id="auth-form">
            ${registering ? `
              <label for="auth-username">Username</label>
              <input id="auth-username" name="username" autocomplete="username"
                minlength="3" maxlength="30" required>
              <label for="auth-email">Email</label>
              <input id="auth-email" name="email" type="email"
                autocomplete="email" required>
            ` : `
              <label for="auth-identifier">Username or email</label>
              <input id="auth-identifier" name="identifier"
                autocomplete="username" required>
            `}
            <label for="auth-password">Password</label>
            <input id="auth-password" name="password" type="password"
              autocomplete="${registering ? "new-password" : "current-password"}"
              minlength="${registering ? "8" : "1"}" required>
            <button class="button button-primary auth-submit" type="submit">
              ${registering ? "Create account" : "Sign in"}
            </button>
          </form>
          <p class="auth-switch">
            ${registering ? "Already have an account?" : "New to Global Messenger?"}
            <button class="text-button" id="auth-switch" type="button">
              ${registering ? "Sign in" : "Create account"}
            </button>
          </p>
        </section>
      </main>`;

    const form = root.querySelector("#auth-form");
    const error = root.querySelector("#auth-error");
    root.querySelector("#auth-switch").addEventListener("click", () => {
      mode = registering ? "login" : "register";
      render();
    });

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submit = form.querySelector('[type="submit"]');
      submit.disabled = true;
      error.textContent = "";
      const formData = new FormData(form);
      try {
        if (registering) {
          await api("/auth/register", {
            method: "POST",
            body: {
              username: formData.get("username"),
              email: formData.get("email"),
              password: formData.get("password"),
            },
          });
          mode = "login";
          notice = "Account created. Sign in with your new credentials.";
          render();
          const identifier = root.querySelector("#auth-identifier");
          if (identifier) {
            identifier.value = formData.get("email");
          }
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
        error.textContent = requestError.message;
      } finally {
        if (submit.isConnected) {
          submit.disabled = false;
        }
      }
    });
  }

  render();
}
