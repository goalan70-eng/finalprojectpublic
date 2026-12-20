import { accountChannel, loginAccount } from "./api.js";

const form = document.querySelector("#login-form");
const button = form.querySelector("button");
const username = document.querySelector("#username");
const password = document.querySelector("#password");
const feedback = document.querySelector("#login-error");

form.addEventListener("submit", async event => {
  event.preventDefault();
  button.disabled = true;
  feedback.hidden = true;
  try {
    await loginAccount(username.value, password.value);
    password.value = "";
    accountChannel?.postMessage("changed");
    window.location.replace("/index.html#ask");
  } catch (error) {
    feedback.textContent = error.code === "invalid_credentials" ? "계정 또는 비밀번호가 맞지 않습니다."
      : error.code === "login_throttled" ? "로그인 요청이 많습니다. 잠시 후 다시 시도해 주세요."
      : "로그인하지 못했습니다. 서버 연결을 확인해 주세요.";
    feedback.hidden = false;
    password.value = "";
    password.focus();
    button.disabled = false;
  }
});
