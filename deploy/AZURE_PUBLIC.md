# Akasha · Azure 공개 시연

초대받은 사용자가 HTTPS로 동시에 접속하는 Linux x86-64 VM용 구성입니다. 시연용 공통 암호를 아는 사람이 새 작업공간을 만들 수 있습니다. 사내 계정 인증과 사용자별 조직 권한이 필요한 자료는 등록하지 마세요.

## 접속과 보관

- 새 브라우저로 입장하면 검증된 시연 PDF 30건과 태그·검색 색인을 개인 작업공간에 복사합니다. 개인별 폴더와 카탈로그를 사용합니다. 한 사람이 삭제하거나 편집한 내용은 다른 사람에게 전달되지 않습니다.
- 문서·태그·열람 등급·색인은 처음 생성한 시점부터 96시간 동안 보관합니다. 만료된 공간은 접근을 차단한 뒤 실행 중인 처리가 끝나면 정리합니다. 서버 정지 중 만료된 자료는 다음 시작 때 정리합니다. 같은 VM에서 컨테이너를 재시작해도 `akasha-public` 프로젝트의 `guest-data` 볼륨을 유지하면 복귀할 수 있습니다. 대화와 개인 API 키는 서버 메모리에서만 유지합니다.
- 브라우저에서 같은 주소를 다시 열면 접속 암호만으로 이어갈 수 있습니다. 8시간 후에는 접속 암호를 다시 입력합니다. **설정 → 데이터 관리·백업 → 개인 복귀 코드**에서 코드를 복사해 두면 로그아웃이나 쿠키 삭제 후, 다른 브라우저에서도 복귀할 수 있습니다. 복귀 코드와 접속 암호를 아는 사람은 같은 작업공간에 접근할 수 있습니다. 공용 PC에서는 로그아웃하세요.
- **내 작업공간 삭제**는 개인 공간을 즉시 폐기합니다. 중요한 자료는 백업 파일과 보호된 개인키를 각각 저장하세요. 복원하려면 암호와 같은 발행 검증 키를 보유한 서버가 필요합니다. 암호화는 내보내는 백업에 적용됩니다. 서버 디스크의 카탈로그에는 일반 문서 내용이 포함됩니다.
- 인원수에 고정 상한을 두지 않습니다. CPU 작업은 순서를 기다릴 수 있고 AI 모델에는 요청 대기열과 토큰 한도가 있습니다. 실제 처리량은 VM, API 할당량, 파일 크기 등에 따라 달라집니다. 남은 메모리나 디스크가 부족하면 새 작업공간 생성을 거절합니다. 한 사람당 시연 문서 포함 최대 100개, 원본 총 1 GiB, PDF당 128 MiB입니다. `AKASHA_WORKSPACES=1`은 준비 단계에서 기본 문서 한 벌을 만들고 용량을 계산하는 값입니다. 공개 접속 인원은 이 값으로 제한하지 않습니다.

## 1. VM 준비

Docker Engine과 Docker Compose v2.24.4 이상이 설치된 Linux VM을 사용하세요. CPU 8개, 메모리 32 GiB인 D8s_v5를 기준으로 앱 컨테이너에는 CPU 6개와 메모리 24 GiB를 배정했습니다. 저장 공간은 사용자 수와 보관량에 맞춰 준비하세요.

1. 사용할 DNS 이름이 VM의 고정 공인 IP를 가리키게 합니다. 접속자는 이 도메인 하나만 사용합니다.
2. Azure 네트워크 보안 그룹과 VM 방화벽에서 TCP 80과 443을 허용합니다. SSH는 관리자의 주소로 제한하고 앱의 8765 포트는 열지 않습니다. Caddy가 인증서를 발급하고 HTTP 요청을 HTTPS로 전환합니다. [Caddy HTTPS 안내](https://caddyserver.com/docs/automatic-https)와 [Azure 네트워크 보안 그룹 안내](https://learn.microsoft.com/azure/virtual-network/network-security-groups-overview)를 참고하세요.
3. 배포 묶음을 VM에 비공개로 옮긴 후 묶음의 최상위 디렉터리에서 실행합니다. 시연 자료는 출처와 공개 범위를 확인한 참여자에게만 제공합니다. 묶음 자체를 웹 서버 경로에 올리거나 Git에 커밋하지 마세요.

```bash
sha256sum --check --quiet SHA256SUMS
sudo docker image load --input images.tar
sudo install -d -m 0700 /etc/akasha /etc/akasha/private
sudoedit /etc/akasha/site.env
```

## 2. 도메인과 AI 연결

`/etc/akasha/site.env`에 실제 도메인과 배포 이름을 입력합니다. 아래 주소는 예시입니다. 도메인에는 프로토콜, 포트, 경로를 쓰지 않습니다.

```dotenv
AKASHA_PUBLIC_HOST=demo.example.org
AKASHA_PUBLIC_PROVIDER=azure
AZURE_OPENAI_ENDPOINT=https://example.openai.azure.com
AZURE_OPENAI_DEPLOYMENT=my-deployment
AZURE_OPENAI_PROFILE=default
AKASHA_TOTAL_TOKENS=250000
```

직접 OpenAI 키를 사용할 때는 `AKASHA_PUBLIC_PROVIDER=openai`로 설정하고 AZURE_OPENAI 항목은 생략합니다. Azure에서 기존 Luna 프로필을 지원하는 배포로 확인한 경우에만 `AZURE_OPENAI_PROFILE=gpt-6-luna`를 지정하세요. 공급자와 배포가 실제로 제공하는 기능은 별도 확인이 필요합니다.

데모 키는 서버가 준비하고, 사용자는 개인 외부 AI로 전환할 수도 있습니다. 방문자의 PC에서 실행되는 Ollama에는 서버가 접근할 수 없어 이 선택지는 로컬 버전에서만 제공합니다. 누적 토큰 한도는 앱 프로세스 단위로 공유하며 재시작할 때 초기화됩니다. 모든 비용을 제한한다는 보장은 없으므로 공급자 측에서도 예산·사용량을 관리하세요.

접속 암호와 공급자 키는 아래 명령으로 입력합니다. 명령 이력이나 환경 설정 파일에 값을 적지 마세요. Linux의 파일 기반 Compose secrets를 이용하며 앱 UID는 10001입니다. [Docker secrets 안내](https://docs.docker.com/compose/how-tos/use-secrets/)

```bash
sudo bash deploy/azure-secrets.sh
sudo bash deploy/azure-public.sh check
sudo bash deploy/azure-public.sh start
sudo bash deploy/azure-public.sh status
```

## 3. 시연 전 확인

`sudo bash deploy/azure-public.sh logs`에서 사전 계산된 본문 벡터 183개를 불러왔고 `Demo ready`가 표시되는지 확인합니다. 등록·OCR·색인 점검이 끝난 뒤 HTTPS가 시작됩니다. 준비 중에도 로그를 확인할 수 있습니다. 준비가 실패하면 도메인과 비밀 파일, Docker 볼륨의 디스크 여유, 모델과 기본 PDF의 버전을 확인하세요.

- 두 브라우저에서 접속과 검색을 확인합니다. 첫 번째에서 문서를 삭제해도 두 번째에는 남아 있어야 합니다.
- 승인된 예시 문서로 AI 답변·이미지 판독을 시험하고 사용량을 확인합니다. 실제 공급자 키와 배포가 필요합니다.
- 소개 책을 따로 전달할 때는 아래 명령에 실제 도메인을 넣습니다. 앱 안의 소개 책은 접속 중인 도메인을 그대로 사용합니다.

```bash
python3 scripts/export_book.py Akasha-Book.html --public-host demo.example.org
```

중지할 때는 `sudo bash deploy/azure-public.sh stop`을 사용합니다. 볼륨을 지우면 개인 자료와 백업 발행 검증 키, 복귀 코드 서명 키가 함께 사라집니다. 이 볼륨을 다른 VM에 옮겨야 한다면 접근 통제와 보관 기한도 함께 유지하세요.

## 개발 작업본에서 다시 묶기

검증한 로컬 백업 런타임 이미지 `akasha-pqc-runtime:4.1.1-node24.20.0`, KURE 모델과 그래프, 기본 PDF와 D8s_v5 사전 색인이 필요합니다. 기존 배포 묶음에는 빌드가 끝난 이미지가 들어 있습니다.

```bash
docker build --target azure-public -t akasha-local:azure-public .
docker pull caddy:2-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
docker tag caddy@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 caddy:2-alpine
docker save -o ../images.tar akasha-local:azure-public caddy:2-alpine
python scripts/package_azure_public.py --images ../images.tar --model "$AKASHA_KURE_MODEL_DIR" --graph "$AKASHA_KURE_OPENVINO_MODEL" --output ../akasha-azure
```
