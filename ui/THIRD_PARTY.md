# 함께 넣은 외부 자료 (ui/)

화면은 이 기기 밖에서 아무것도 받지 않습니다. 아래 파일은 2026-12-08에 한 번 내려받아 저장소에 넣은 사본입니다.

| 자료 | 판 | 넣은 파일 | 받은 곳 | 라이선스 |
|---|---|---|---|---|
| Pretendard (가변 글꼴) | 1.3.9 | `fonts/PretendardVariable.woff2` (2,057,688바이트, SHA-256 `9599f12fd42fc0bce1cd50b47a0c022e108d7aa64dd0d1bb0ed44f3282d900b4`) | npm `pretendard@1.3.9`의 `dist/web/variable/woff2/PretendardVariable.woff2` (jsDelivr 경유) | SIL Open Font License 1.1 — `fonts/LICENSE-Pretendard.txt` (GitHub `orioncactus/pretendard` v1.3.9의 `LICENSE`) |
| Lucide (아이콘) | lucide-static 1.88.0 | `icons/`에서 첫 줄에 `@license lucide-static`이 있는 SVG 37개 | npm `lucide-static@1.88.0`의 `icons/` (jsDelivr 경유) | ISC, Feather에서 온 아이콘은 MIT 고지 포함 — `icons/LICENSE-Lucide.txt` |

- `icons/akasha-*.svg`는 Akasha 화면용으로 직접 제작했으며 위 Lucide 사본에 포함되지 않습니다.
- 글꼴은 `styles.css`의 `@font-face`가 같은 서버에서 읽습니다. 파일이 없으면 시스템 글꼴(Segoe UI, 맑은 고딕)로 보입니다.
- 아이콘은 `styles.css`가 `mask-image`로 읽어 글자색으로 칠합니다(`[data-icon="이름"]`). 아이콘은 꾸밈이며, 단추의 뜻은 글자나 `aria-label`에 있습니다.
- 파일을 고치지 않았습니다. 판을 올릴 때는 이 표와 해시를 함께 고칩니다.
