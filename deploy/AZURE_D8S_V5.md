# Azure Standard_D8s_v5에서 문서 임베딩 실행하기

[Microsoft의 Dsv5 사양](https://learn.microsoft.com/en-us/azure/virtual-machines/sizes/general-purpose/dsv5-series)에 따르면 D8s_v5는 vCPU 8개와 메모리 32 GiB를 제공하며 로컬 임시 디스크는 없습니다. 모델 파일과 Docker 데이터는 VM의 관리 디스크에 두세요. Akasha의 임시 작업공간은 서버를 재시작하면 정리됩니다. 보관할 자료는 재시작 전에 백업하세요.

이 설정은 한 명이 시연하는 동안 문서를 등록하고 검색하는 용도입니다. [Azure OpenAI 연결](AZURE_OPENAI.md)은 별도로 설정합니다.

## 조정한 항목

| 항목 | D8s_v5 설정 |
| --- | --- |
| Docker 앱 전체 | CPU 6개 분량, 메모리 24 GiB 상한 |
| OpenVINO | CPU 최대 4스레드, 추론 스트림 1개, FP32 |
| 문서와 미리보기 | 한 번에 한 구간 처리 후 대기 중인 검색에 순서 양보 |
| 색인과 검색 | 기존 384토큰 구간, 48토큰 중첩, 페이지 저장 단위와 검색 방식 유지 |
| Docker 캐시 상한 | 검색 512 MiB, 수정본 재사용 64 MiB, 작업공간 벡터 파일 256 MiB |
| Docker 작업공간 | 한 곳, 무거운 작업 한 번에 한 건 |

서로 다른 길이의 구간을 한 번에 계산할 때 필요한 빈 토큰을 줄입니다. 검색 중 모델이 바쁘면 기존 키워드 검색이 계속 동작합니다. 문서 임베딩과 임베딩 기반 검색은 기본으로 켜지며 설정에서 각각 끌 수 있습니다.

계산 묶음이 바뀌면 소수점 아래에서 결과가 조금 달라질 수 있습니다. D8s_v5는 `.kure-ov-b1-v3.sqlite3`에 따로 저장합니다. 기존 OpenVINO의 `.kure-ov-v3.sqlite3`는 보존됩니다. 설정을 처음 전환한 뒤 새 색인을 만들 시간이 필요합니다. 사전 색인을 만들 때도 서버와 같은 프로필을 지정하세요.

## Linux VM에서 준비하기

[자동차 시연 문서 30건](README.md#자동차-시연-문서)을 첫 접속 전에 준비하려면 서버를 띄우기 전에 VM의 `data/automotive-demo/`에 검증한 PDF 30건과 D8s_v5용 `kure-*.json`을 놓으세요. 이 폴더는 읽기 전용으로 연결됩니다. 원본만 있으면 시작 시 해당 프로필로 임베딩을 만듭니다. 호환되지 않는 다른 프로필의 벡터는 사용하지 않습니다.

```bash
export AKASHA_PREPARE_DEMO=1
export AKASHA_DEMO_START_PERIOD=30m
```

이 값은 아래의 Compose 실행과 같은 셸에서 지정하세요. 원본 중 하나라도 누락되거나 변경된 경우, 또는 색인 검증이 실패한 경우 서비스가 시작되지 않습니다. `docker compose "${vm[@]}" logs -f akasha`에서 `Demo ready`와 접속 주소를 확인하세요. `AKASHA_PREPARE_DEMO=0`이 기본값이며 이 경우에는 일치하는 PDF만 첫 접속 후 등록합니다.

저장소 루트에서 [KURE 설치 안내](KURE.md)에 따라 검증한 모델, 그래프, Linux용 Python 3.12 OpenVINO 2026.5.1 패키지의 경로를 지정하세요. 아래 경로는 예시입니다.

```bash
export AKASHA_KURE_MODEL_DIR=/srv/akasha/models/kure-sparse-nano
export AKASHA_KURE_OPENVINO_MODEL=/srv/akasha/models/kure-pooled.onnx
export AKASHA_KURE_OPENVINO_PACKAGES=/srv/akasha/openvino-linux-cp312

base=(-f compose.yaml -f compose.capacity.yaml -f compose.kure.yaml -f compose.kure-openvino.yaml)
vm=("${base[@]}" -f compose.azure-d8s-v5.yaml)
docker compose "${vm[@]}" config --quiet
docker compose "${vm[@]}" build akasha
```

기존 통합 이미지로 레이아웃 분석도 사용한다면 [통합 실행 안내](INTEGRATED.md)의 구성에 OpenVINO와 D8s_v5 설정을 이 순서로 마지막에 더하세요. 기본 구성은 레이아웃 모델을 추가로 요구하지 않습니다.

### VM 내부에서 확인하기

```bash
docker compose "${vm[@]}" up -d
docker compose "${vm[@]}" ps
curl -fsS "http://127.0.0.1:${AKASHA_PORT:-8765}/healthz"
```

브라우저에서 문서를 등록하고 검색 준비가 완료되는지 확인하세요. 등록 상태의 `semantic.document_engine`은 `openvino`, `semantic.state`는 `completed`여야 합니다. 기존 설정으로 돌아가려면 백업 후 마지막 D8s_v5 구성만 빼고 다시 시작하세요.

## Windows VM에서 실행하기

기존 Windows 실행기에서 KURE와 그래프를 찾는 경우 다음과 같이 실행합니다. 첫 명령은 설정만 확인합니다. 포트는 사용 가능한 번호로 바꿔도 됩니다.

```powershell
.\deploy\start-chat.ps1 -AzureD8sV5 -CheckOnly
.\deploy\start-chat.ps1 -AzureD8sV5 -Port 19436
```

이 옵션은 Windows에서 프로세스에 논리 프로세서의 75%를 배정하고 유휴 시 자동 가속을 끕니다. 직접 지정한 `AKASHA_CPU_PERCENT`나 더 낮은 스레드 제한을 존중합니다. 옵션을 빼면 일반 PC의 기존 동작으로 돌아갑니다. `-Embeddings Off`는 우선 적용됩니다. 위 표의 Docker 용량 제한은 Windows 실행기에 적용되지 않습니다.

## 웹 공개 전 확인할 사항

이 문서의 로컬 구성은 호스트의 127.0.0.1에만 포트를 엽니다. 여러 사용자가 외부에서 접속하는 시연은 [Azure HTTPS 배포 안내](AZURE_PUBLIC.md)를 따르세요. 공개 전용 이미지에는 Linux용 OpenVINO와 백업 실행 환경이 포함됩니다.
