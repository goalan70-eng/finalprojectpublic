# Windows 휴대용 앱

Python 3.12가 설치된 Windows 환경에서 [기본 의존성](../requirements-t07.txt)을 설치합니다. 아래 예시는 저장소 루트에서 실행합니다.

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -X utf8 -B portable/build.py --out dist/Akasha --zip
```

모델을 포함하려면 [KURE 설정](../deploy/KURE.md)에 맞는 런타임과 모델을 준비한 뒤 새 출력 폴더를 지정합니다.

```powershell
& $python -X utf8 -B portable/build.py --out dist/AkashaKure --zip --kure-model models/kure-sparse-nano --openvino-graph models/kure-pooled.onnx
```

압축을 푼 다음 실행 창에서 접속 암호를 설정하세요. 미리 준비한 암호 파일을 사용하려면 `AKASHA_ENTRY_PASSWORD_FILE`에 외부 파일의 절대 경로를 지정합니다. 암호나 API 키, 개인 문서가 들어 있는 폴더를 배포하지 마세요. [사용 안내](사용안내.md)와 포함된 소프트웨어의 라이선스를 확인하세요.
