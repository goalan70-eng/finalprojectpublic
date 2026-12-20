# 통합 실행 안내

로컬 검색은 [기본 컨테이너](README.md#컨테이너로-실행)로 사용할 수 있습니다. 추가 엔진을 쓰는 경우 필요한 이미지와 모델은 별도로 준비하세요. [검색 엔진 설정](KURE.md)에서 구성별 경로를 확인할 수 있습니다.

## 장치 사용 범위

`Dockerfile.integrated`는 CPU 기반 레이아웃 분석과 백업이 필요한 서버에서 사용하는 선택 구성입니다. 이미지 이름은 파일의 `FROM` 항목을 확인하세요. `deploy/layout/`에는 실행 중 사용하는 표·그림 위치 분석 모듈만 들어 있습니다. `deploy/layout-config.json`은 컨테이너 안의 모델과 작업 폴더 경로를 지정합니다.

- `compose.integrated.yaml`을 함께 쓰려면 이미지와 읽기 전용 모델 경로를 준비하세요.
- `compose.kure.yaml`로 KURE 검색을, `compose.kure-openvino.yaml`로 OpenVINO 실행 환경을 선택할 수 있습니다.
- `compose.capacity.yaml`은 여러 사용자의 문서 개수와 저장 공간 한도를 조정합니다.
- 공개 인터넷에 서비스를 연결할 경우 [HTTPS 배포 안내](AZURE_PUBLIC.md)를 먼저 확인하세요. 배포 이미지, 모델, 문서, 인증 정보와 운영 데이터는 이 저장소에 포함하지 않습니다.
