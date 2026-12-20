# Akasha에서 Microsoft Azure OpenAI 연결하기

Akasha와 검색 색인은 이 PC에서 실행됩니다. AI 요청은 선택한 Azure 배포로 보냅니다. Azure에 앱 서버나 모델 배포를 새로 만들지 않습니다.

## 앱에서 연결하기

1. Azure에서 [Responses API](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/responses)와 도구 호출을 지원하는 모델을 배포합니다. 표나 그림을 판독하려면 이미지 입력도 지원해야 합니다.
2. **설정 → AI 연결 → 외부 AI**에서 **Microsoft Azure OpenAI**를 고릅니다.
3. Azure 리소스의 **키 및 엔드포인트**에서 HTTPS 엔드포인트를 복사하고, 배포 목록에 표시되는 **배포 이름**을 입력합니다. 예를 들어 GPT Luna를 `team-research`라는 이름으로 배포했다면 `team-research`를 입력합니다.
4. GPT Luna 배포에 한해 **배포 모델 → GPT Luna**를 선택하면 기능별 추론 수준을 조정할 수 있습니다. **배포 기본값**을 사용하면 앱은 추론 수준을 지정하지 않습니다.
5. 같은 리소스의 **Azure API 키**를 입력하고 전송 및 비용 안내를 확인한 뒤 **키 확인하고 연결**을 누릅니다. 확인 요청에는 문서 내용이 포함되지 않으며 API 비용이 발생할 수 있습니다.
6. 연결된 배포 이름을 확인하고 공유해도 되는 문서로 질문하세요. 외부 전송 등급, 태그 검토 동의와 이미지 판독 확인 절차가 그대로 적용됩니다.

[Microsoft의 v1 주소 규격](https://learn.microsoft.com/en-us/azure/foundry/openai/api-version-lifecycle)에 따라 `https://리소스명.openai.azure.com/` 또는 `https://리소스명.services.ai.azure.com/` 형식을 사용합니다. `/openai/v1/`이나 `/openai/v1/responses`까지 복사해도 됩니다. 쿼리 문자열이나 프로젝트별 경로를 제거하세요. 앱은 외부 주소로의 리디렉션을 따르지 않습니다.

Azure 키는 외부 AI 연결에만 사용됩니다. 기존 데모 키는 일반 OpenAI용입니다. 연결 실패 시 이전 연결이 유지되므로 다시 질문하기 전에 현재 연결 표시를 확인하세요. API 키 인증이 비활성화된 리소스, Microsoft Entra ID 전용 인증, 사용자 지정 게이트웨이는 이 연결 방식에서 지원하지 않습니다.

## 실행 시 미리 연결하기

앱 화면에서 등록할 경우 이 단계는 생략하세요. 시작 모델을 지정하려면 서버를 실행하는 프로세스에 다음 값을 설정합니다.

| 환경 변수 | 값 |
| --- | --- |
| `AZURE_OPENAI_ENDPOINT` | Azure 리소스 엔드포인트 |
| `AZURE_OPENAI_DEPLOYMENT` | Azure의 배포 이름 |
| `AZURE_OPENAI_API_KEY` | 같은 리소스의 키. 저장소나 실행 명령에 직접 적지 마세요. |
| `AZURE_OPENAI_PROFILE` | 선택 사항. 기본은 `default`, GPT Luna는 `gpt-6-luna` |

프로젝트 루트에서 PowerShell로 실행합니다. 첫 명령은 로컬 설정과 이미지 판독 준비만 확인합니다. 키 유효성, 배포 상태, 리전과 사용 한도는 Azure에 실제로 연결해야 확인할 수 있습니다.

```powershell
.\deploy\start-chat.ps1 -Provider azure -CheckOnly
.\deploy\start-chat.ps1 -Provider azure -Port 19439
```

서버 시작 시 지정한 키는 해당 서버의 기본 연결에 사용됩니다. 작업공간별로 키를 분리하려면 기본 연결 없이 시작하고 각 화면에서 직접 등록하세요.
