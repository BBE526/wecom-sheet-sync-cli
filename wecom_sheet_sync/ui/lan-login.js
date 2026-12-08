(() => {
  "use strict";
  const form = document.getElementById("lan-login-form");
  const field = document.getElementById("lan-code");
  const message = document.getElementById("lan-message");
  const enter = document.getElementById("lan-enter");
  enter.disabled = false;

  field.addEventListener("input", () => {
    field.removeAttribute("aria-invalid");
    message.textContent = "";
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (enter.disabled) return;
    const code = field.value.trim();
    if (!code) {
      message.textContent = "请输入访问码。";
      field.setAttribute("aria-invalid", "true");
      field.focus();
      return;
    }
    enter.disabled = true;
    field.readOnly = true;
    message.textContent = "";
    enter.textContent = "正在验证…";
    try {
      const response = await fetch("/api/team/login", {
        method: "POST", credentials: "same-origin",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({code})
      });
      const result = await response.json();
      if (response.ok && result.ok) {
        field.value = "";
        window.location.replace("/");
        return;
      }
      message.textContent = result.error || "验证失败，请重试。";
      if (response.status === 403) {
        field.setAttribute("aria-invalid", "true");
        field.select();
      }
    } catch {
      message.textContent = "连接失败，请确认仍连着公司 Wi-Fi，再试一次。";
    }
    field.readOnly = false;
    enter.disabled = false;
    enter.textContent = "进入建表页面";
    field.focus();
  });
})();
