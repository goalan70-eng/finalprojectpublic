"""Parse and validate HTTP server settings before opening the selected workspace."""

import argparse
import os
from pathlib import Path

from . import model_clients, reading
from .authorization import GRADES
from .web_catalog import load_topic_editors


def _bound(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("0 이상의 정수여야 합니다")
    return value


def reader_bounds(cli):
    """Token caps are opt-in. An explicit zero total still prevents paid requests."""
    cli.add_argument("--reader-request-tokens",type=_bound,default=reading.REQUEST_TOKENS,
                     help="질문 하나에 쓸 토큰 상한(기본 상한 없음, 0이면 상한 없음)")
    cli.add_argument("--reader-total-tokens",type=_bound,
                     help="서버 실행 중 누적 토큰 상한(기본 상한 없음, 0이면 외부 읽기 요청 차단)")
    cli.add_argument("--reader-request-seconds",type=_bound,default=reading.REQUEST_SECONDS,
                     help=f"질문 하나에 쓸 시간 상한(초, 기본 {reading.REQUEST_SECONDS}). 모델 호출 사이에 확인하므로 진행 중인 호출은 "
                          "끝까지 기다린다. 넘으면 그때까지 받은 답이 있으면 그 답을, 없으면 실패를 돌려준다. 0이면 상한 없음")
    cli.add_argument("--reader-read-chars",type=_bound,default=reading.MAX_READ_CHARS,
                     help=f"질문 하나에서 AI에게 넘길 보고서 글의 상한(글자 수, 기본 {reading.MAX_READ_CHARS:,}). 읽은 쪽과 찾기 결과를 "
                          "함께 센다. 0이면 프로그램 기본값")


def reader_budget(args):
    """Keep usage accounting enabled even when the operator has set no caps."""
    return reading.Budget(getattr(args, "reader_request_tokens", None) or None, getattr(args, "reader_total_tokens", None),
                          seconds=getattr(args, "reader_request_seconds", None) or None,
                          chars=getattr(args, "reader_read_chars", None) or None)


def parse_server_args(description, argv=None):
    cli = argparse.ArgumentParser(description=description)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--db", type=Path, help="로컬 단일 사용자 카탈로그")
    mode.add_argument("--workspace-root", type=Path, help="인증 서버의 계정 및 작업공간 루트")
    mode.add_argument("--guest-root", type=Path, help="데모 서버의 임시 작업공간 루트")
    cli.add_argument("--no-demo-documents", dest="demo_documents", action="store_false",
                     help="자동차 기업·기술 예시 PDF 없이 시작")
    cli.add_argument("--prepare-demo", action="store_true", default=os.environ.get("AKASHA_PREPARE_DEMO") == "1",
                     help="첫 접속 전 기본 PDF 전체의 등록, 태그와 KURE 임베딩을 완료합니다.")
    from .guest_chat import PROVIDERS as guest_providers
    from . import public_demo
    cli.add_argument("--public-host", help="HTTPS 프록시에서 사용할 시연 전용 도메인")
    cli.add_argument("--guest-chat", choices=guest_providers,
                     help="게스트 문서 질의에 사용할 API 또는 Ollama 모델")
    cli.add_argument("--guest-chat-switch", action="store_true",
                     help="이 PC의 게스트 작업공간에서 API 키, 데모 키와 Ollama 연결 허용")
    cli.add_argument("--topic-recommendations", action="store_true", help="게스트 작업공간의 근거 기반 주제 추천 실험")
    cli.add_argument("--topic-discovery", action="store_true", help="게스트가 올린 문서에서 새 주제 후보 추출")
    cli.add_argument("--auto-topics", action=argparse.BooleanOptionalAction, default=True,
                     help="주제 추출 모드에서 직접 선택하지 않은 문서에 색인 완료 후 대표 태그 자동 적용")
    cli.add_argument("--topic-nli-model", type=Path, help="선택 사항 · 로컬 Horizon Labs CPU 모델 폴더")
    cli.add_argument("--topic-nli-revision", help="로컬 주제 모델의 원본 커밋 SHA")
    cli.add_argument("--account-reader-setup", action="store_true",
                     help="허용된 계정에서만 개별 AI 연결 설정을 엽니다")
    cli.add_argument("--approved",type=Path,help="승인 목록(JSON). 없으면 --upload-dir로 올린 파일만 씁니다")
    cli.add_argument("--upload-dir",type=Path,help="승인 목록에 없는 PDF·PPTX·DOCX·XLSX·CSV도 올리면 이 폴더에 저장하고 등록합니다"
                                                 "(이 사용자만 읽음, 5등급 사용자만 올릴 수 있음). "
                                                 "--approved가 없으면 기본값 <카탈로그 폴더>/uploads")
    cli.add_argument("--principal")
    cli.add_argument("--user-grade",choices=GRADES,default=GRADES[0],
                     help="이 서버 사용자의 등급(1~5, 5등급이 가장 높음, 기본 1). 파일 업로드는 5등급에서만 됩니다")
    cli.add_argument("--simulated-identities",type=Path,help="합성 자료 전용 가상 조직 설정")
    cli.add_argument("--topic-editors",type=Path,help="주제를 고칠 수 있는 사람 목록 파일 {\"editors\": [...]}")
    cli.add_argument("--collection",choices=("domain","synthetic","benchmark"),default="domain")
    cli.add_argument("--events",type=Path)
    cli.add_argument("--ui-dir",type=Path)
    cli.add_argument("--entry-lock", action=argparse.BooleanOptionalAction, default=None,
                     help="화면을 열기 전에 서버에서 접속 암호 확인 (게스트·개인 웹 화면 기본 사용)")
    cli.add_argument("--visual-index-file", type=Path, help="실험용 원문 해시 기반 시각 영역 색인")
    cli.add_argument("--visual-dense-cache", type=Path, help="오프라인 시각 문맥 벡터 캐시")
    cli.add_argument("--visual-luna-replay",type=Path,help="명시적 심층 분석에 사용할 검증된 Luna 재생 파일")
    cli.add_argument("--visual-layout-config",type=Path,help="요청 시 실행하는 로컬 시각 분석 작업자 설정")
    cli.add_argument("--visual-read",action="store_true",
                     help="선택한 PDF 원문 페이지·영역의 AI 판독 기능 켜기 (기본 꺼짐, 롤백 스위치)")
    cli.add_argument("--local-model",type=Path,help="운영자가 검증한 로컬 생성 프로필(--narrative-publication과 함께 주면 설명형 답변 계약의 생성기로 연결)")
    cli.add_argument("--exact-token-gguf",type=Path,help="선택 사항 · 검증된 로컬 어휘 계수용 GGUF")
    cli.add_argument("--narrative-publication",action="store_true",
                     help="검사를 통과한 서술 답변 게시(기본 꺼짐, 운영자 설정 · 계약 U1)")
    cli.add_argument("--port",type=int,default=8765)
    cli.add_argument("--bind-host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1",
                     help="기본 루프백. 컨테이너에서만 0.0.0.0을 사용하고 호스트 루프백에 포트를 게시합니다.")
    cli.add_argument("--dense-model",type=Path,help="BGE-M3 모델 폴더 (기본: RH_DENSE_MODEL, 없으면 <제품>/models/bge-m3)")
    cli.add_argument("--dense-cache",type=Path,help="벡터 캐시 (기본: RH_DENSE_CACHE, 없으면 <카탈로그>.dense.sqlite3)")
    cli.add_argument("--dense-device",help="질문 임베딩 장치 (기본: RH_DENSE_DEVICE, 없으면 cpu)")
    cli.add_argument("--no-embeddings",action="store_true",help="임베딩 모델 로드, 벡터 생성과 임베딩 검색을 모두 끔")
    cli.add_argument("--feedback-ranking", choices=("off", "shadow", "active"), default="active",
                     help="같은 질문에 대한 자료 선호 적용 방식 (기본 active, shadow는 비교만 수행)")
    cli.add_argument("--embedding-choice", choices=("ask", "on", "off"), help="문서 임베딩 초기 설정 (모델이 있으면 기본 on, ask는 첫 접속 시 선택)")
    cli.add_argument("--no-dense",action="store_true",help="BGE-M3만 끔 (RH_DENSE=off와 같음, KURE 설정은 유지)")
    cli.add_argument("--no-dense-fill",action="store_true",
                     help="시작할 때 빠진 BGE-M3 쪽 벡터를 뒤에서 채우지 않음 (dense-fill 명령으로 따로 채움)")
    cli.add_argument("--reader-provider",choices=("auto","anthropic","openai","gemini","azure","ollama"),
                     help="도구로 읽는 답변 경로에 모델 연결(기본 꺼짐, 시작 화면에서도 연결할 수 있음). 키는 환경 변수 "
                          "ANTHROPIC_API_KEY·OPENAI_API_KEY·GEMINI_API_KEY 중 하나로 주며, auto는 키가 있는 한 회사를 고른다. "
                          "문서 글과 쪽 그림이 그 회사로 전송된다. ollama는 이 PC의 Ollama 모델을 쓰며(--reader-model-id로 "
                          "모델 이름 지정) 밖으로 보내지 않는다")
    cli.add_argument("--reader-model-id",help="모델 이름 지정(기본: 그 회사의 소형 저가 모델, ollama는 필수)")
    cli.add_argument("--no-reader-setup",dest="reader_setup",action="store_false",
                     help="시작 화면에서 AI 연결을 바꾸지 못하게 잠근다(기본: 허용)")
    cli.add_argument("--ollama-port",type=int,default=model_clients.OLLAMA_PORT,
                     help="이 PC의 Ollama 포트(기본 11434, 주소는 항상 127.0.0.1)")
    cli.add_argument("--reader-effort", choices=model_clients.EFFORTS,
                     help="초기 답변 추론 수준 (기본은 기능별 추천값)")
    reader_bounds(cli)
    args = cli.parse_args(argv)
    if args.prepare_demo and (not args.guest_root or not args.ui_dir or not args.topic_discovery
                              or not args.demo_documents or args.no_embeddings or args.embedding_choice in ("ask", "off")):
        cli.error("--prepare-demo requires a guest UI, topic discovery, demo documents and enabled embeddings")
    if args.entry_lock is None:
        args.entry_lock = args.ui_dir is not None and args.workspace_root is None
    if args.entry_lock and (args.ui_dir is None or args.workspace_root is not None):
        cli.error("--entry-lock requires a guest or personal web UI")
    args.explicit_reader_effort = args.reader_effort is not None
    args.reader_effort = args.reader_effort or "low"
    try:
        public = public_demo.validate(args)
    except ValueError as error:
        cli.error(str(error))
    if not public and args.guest_chat and (args.guest_root is None or args.bind_host != "127.0.0.1"):
        cli.error("--guest-chat requires --guest-root and --bind-host 127.0.0.1")
    if not public and args.guest_chat_switch and (args.guest_root is None or args.bind_host != "127.0.0.1" or not args.reader_setup):
        cli.error("--guest-chat-switch requires local guest reader setup")
    if args.guest_chat == "ollama" and not args.reader_model_id:
        cli.error("--guest-chat ollama 사용 시 --reader-model-id에 설치한 모델 이름을 지정하세요.")
    if (args.topic_recommendations and not args.guest_root) or (
            (args.topic_nli_model or args.topic_nli_revision or args.topic_discovery) and not args.topic_recommendations):
        cli.error("Topic recommendations require --guest-root and --topic-recommendations")
    if args.topic_nli_model or args.topic_nli_revision:
        if not args.topic_nli_model or not args.topic_nli_revision:
            cli.error("Provide both --topic-nli-model and --topic-nli-revision")
        from .topic_nli import LocalTopicNLI
        try:
            args.topic_classifier = LocalTopicNLI(args.topic_nli_model, args.topic_nli_revision)
        except (OSError, ValueError) as error:
            cli.error(str(error))
    if args.workspace_root is not None or args.guest_root is not None:
        if (any((args.principal, args.approved, args.upload_dir, args.events, args.topic_editors,
                 args.simulated_identities, args.local_model, args.exact_token_gguf, args.reader_provider,
                 args.dense_cache, args.narrative_publication)) or args.collection != "domain"
                or args.user_grade != GRADES[0] or args.dense_device not in (None, "cpu")
                or args.account_reader_setup and (not args.reader_setup or args.guest_root is not None)):
            cli.error("작업공간 모드는 직접 지정한 공유 카탈로그나 모델 연결을 사용할 수 없습니다.")
        return args
    if args.principal is None or args.account_reader_setup:
        cli.error("단일 사용자 서버는 --principal이 필요합니다.")
    if args.approved is None and args.upload_dir is None:
        args.upload_dir = args.db.resolve().parent / "uploads"
    if args.simulated_identities is not None and args.reader_provider is not None:
        cli.error("Simulated identities require synthetic data and no model runtime")
    if args.topic_editors is not None:
        try:
            load_topic_editors(args.topic_editors)   # checked again by App; here for a plain message at start
        except ValueError as problem:
            cli.error(str(problem))
    args.reader_model = None
    if args.reader_provider:
        try:
            from . import azure_openai
            args.reader_model = (
                model_clients.ollama_driver(args.reader_model_id or "", args.ollama_port) if args.reader_provider == "ollama"
                else azure_openai.from_environment(args.reader_model_id, args.reader_effort) if args.reader_provider == "azure"
                else model_clients.from_environment(args.reader_provider, args.reader_model_id, args.reader_effort))
        except ValueError as problem:
            cli.error(str(problem))
    return args
