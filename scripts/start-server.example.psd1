# Start-ResearchHarness.ps1 설정 예시. start-server.psd1로 복사해서 고친다(저장소에 올리지 않음).
# 인자로 준 값이 이 파일보다 먼저다. 비워 둔 값은 기본값(아래 설명)을 쓴다.
@{
    # 제품을 실행할 Python. 모델 라이브러리가 제품 venv에 없으면 그것이 있는 Python + ProductSite.
    Python      = 'D:\Akasha\.venv\Scripts\python.exe'
    ProductSite = ''
    Catalog     = 'D:\data\catalog.sqlite3'
    # 승인 목록. 비우면 목록 없이 화면에서 올린 파일만 쓴다(UploadDir, 기본 <카탈로그 폴더>\uploads).
    Approved    = 'D:\data\approved.json'
    # 채우면 승인 목록이 있어도 목록에 없는 파일을 올려 등록할 수 있다(올린 사람만 읽음).
    UploadDir   = ''
    Principal   = 'corpus-dev-reader'
    Collection  = 'domain'
    Port        = 8765
    # 비우면 RH_DENSE_MODEL, 그것도 없으면 <제품>\models\bge-m3
    Model       = ''
    # 비우면 RH_DENSE_CACHE, 그것도 없으면 <카탈로그>.dense.sqlite3
    Cache       = ''
    # 질문 임베딩 장치. 비우면 cpu (답변 생성 모델과 GPU를 다투지 않게). 'cuda' 선택 가능.
    Device      = ''
    # 서버 시작 전 채우기의 장치. 비우면 Device와 같음. 많이 채울 때 'cuda'가 빠르다.
    FillDevice  = ''
    UiDir       = ''
    Events      = ''
    NoDense            = $false
    SkipFill           = $false
    # AI 읽기 경로(외부 모델). 비우면 꺼짐. 'auto', 'openai', 'anthropic', 'gemini' 중 선택
    ReaderProvider     = ''
    ReaderModelId      = ''
    ReaderEffort       = 'low'
    # 양수를 지정하면 해당 토큰 상한을 적용합니다. 이 실행 스크립트는 0이면 옵션을 생략합니다.
    ReaderRequestTokens = 0
    ReaderTotalTokens   = 0
    SkipPictureMeasure  = $false
}
