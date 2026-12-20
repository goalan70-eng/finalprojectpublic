// The question screen opened from disk (file://): browsers refuse its module scripts there, and it needs the
// local server to search anyway. A classic script, so this one notice still shows and says what to do.
if (location.protocol === "file:") {
  const notice = document.createElement("p");
  notice.className = "file-notice";
  notice.setAttribute("role", "alert");
  notice.textContent = "이 질문 화면은 파일로 열면 동작하지 않습니다. 서버를 켠 뒤 브라우저에서 "
    + "http://127.0.0.1:8765/ 처럼 서버 주소로 여세요.";
  document.body.prepend(notice);
}
