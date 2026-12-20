import argparse
from importlib.metadata import PackageNotFoundError
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3

from .authorization import GRADES, DocumentPolicy, principal_id
from . import dense
from .backup import copy_catalog
from .catalog_state import RELATION_KINDS, Relationship, Work, content_label
from .contracts import Failure
from .events import Events
from .cli_queries import resolve, search
from .storage import Catalog


def arguments():
    parser = argparse.ArgumentParser(description="Akasha — 로컬 연구보고서 근거 서고")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--events", type=Path, help="메타데이터 전용 JSONL 기록")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("register")
    add.add_argument("source", type=Path)
    add.add_argument("--rights", choices=("approved-local", "public", "synthetic"), required=True)
    add.add_argument("--rights-note", help="확인된 라이선스 또는 승인 근거")
    add.add_argument("--collection", choices=("domain", "synthetic", "benchmark"), required=True)
    add.add_argument("--allow", action="append", required=True)
    add.add_argument("--deny", action="append", default=[])
    add.add_argument("--expected-sha256")
    add.add_argument("--relation",choices=RELATION_KINDS)
    add.add_argument("--related-document")
    add.add_argument("--provenance")
    add.add_argument("--label")
    add.add_argument("--access-grade", choices=GRADES, dest="access_grade_id", metavar="1..5",
                     help="열람 등급 (새 등록은 기본 1, 다시 등록할 때 빼면 저장된 등급 유지)")
    query = sub.add_parser("search")
    query.add_argument("question")
    query.add_argument("--principal", required=True)
    query.add_argument("--collection", choices=("domain", "synthetic", "benchmark"), default="domain")
    query.add_argument("--limit", type=int, choices=range(1, 51), default=5, metavar="1..50")
    query.add_argument("--grade", choices=GRADES, default="1", help="이 등급까지의 보고서만 찾음 (기본 1)")
    source = sub.add_parser("resolve")
    source.add_argument("evidence_id")
    source.add_argument("--principal", required=True)
    source.add_argument("--output", type=Path, required=True)
    source.add_argument("--grade", choices=GRADES, default="1", help="이 등급까지의 보고서만 엶 (기본 1)")
    show = sub.add_parser("catalog-show")
    show.add_argument("document_id")
    meta = sub.add_parser("catalog-meta")
    meta.add_argument("document_id")
    meta.add_argument("--label",required=True)
    policy = sub.add_parser("catalog-policy")
    policy.add_argument("document_id")
    policy.add_argument("--allow",action="append",required=True)
    policy.add_argument("--deny",action="append",default=[])
    revoke = sub.add_parser("catalog-revoke-family")
    revoke.add_argument("document_id")
    revoke.add_argument("--principal",required=True)
    withdraw = sub.add_parser("catalog-withdraw", help="문서 하나를 카탈로그에서 완전히 지움 (원본·쪽 글·판독·권한·측정값, 업로드 폴더의 사본). 되돌릴 수 없음")
    withdraw.add_argument("document_id")
    withdraw.add_argument("--confirm",required=True,metavar="DOCUMENT_ID",help="지울 문서 ID를 한 번 더 적음")
    withdraw.add_argument("--dense-cache",type=Path,
                          help="이 문서 쪽의 벡터를 지울 BGE-M3 벡터 캐시 (기본: RH_DENSE_CACHE 또는 카탈로그 옆 *.dense.sqlite3)")
    backup = sub.add_parser("backup")
    backup.add_argument("--output",type=Path,required=True)
    restore = sub.add_parser("restore")
    restore.add_argument("--backup",type=Path,required=True)
    sub.add_parser("refresh-observations")
    sub.add_parser("measure-pictures", help="그림 쪽 판정에 쓰는 쪽 스케치 값과 쪽 수를 미리 재어 둠 (그 값이 없는 PDF만)")
    fill = sub.add_parser("dense-fill", help="빠진 BGE-M3 쪽 벡터를 채움 (등록된 모든 문서)")
    fill.add_argument("--model", type=Path)
    fill.add_argument("--cache", type=Path)
    fill.add_argument("--device")
    tag = sub.add_parser("tag", help="규칙 태그를 붙이고, --provider가 있으면 주제 목록과 문서별 AI 태그를 붙임")
    tag.add_argument("--approved", type=Path, required=True)
    tag.add_argument("--principal", required=True)
    tag.add_argument("--collection", choices=("domain", "synthetic", "benchmark"), default="domain")
    tag.add_argument("--grade", choices=GRADES, default=GRADES[-1],
                     help="이 등급까지의 보고서에 태그를 붙임 (기본: 가장 높은 등급)")
    tag.add_argument("--provider", choices=("anthropic", "openai", "gemini", "auto"))
    tag.add_argument("--regenerate-topics", action="store_true", help="주제 목록을 다시 만들고 모든 문서의 주제를 다시 붙임")
    tag.add_argument("--retag", action="store_true",
                     help="담당자 수정 뒤 이미 태깅된 문서도 모두 다시 태깅(비용 발생, 먼저 --dry-run으로 문서 수 확인)")
    tag.add_argument("--novelty-threshold", type=float)
    tag.add_argument("--no-new-topics", action="store_true",
                     help="맞는 주제가 없는 문서에 AI가 새 주제를 만들지 않는다 (기본: 한 번에 최대 5개 추가)")
    tag.add_argument("--limit", type=_positive, help="이번 실행에서 AI에 물을 문서 수 상한")
    tag.add_argument("--dry-run", action="store_true", help="보낼 문서 수와 글자 수만 셈 (아무것도 쓰지 않음)")
    tag.add_argument("--dense-model", type=Path)
    tag.add_argument("--dense-cache", type=Path)
    tag.add_argument("--dense-device")
    return parser.parse_args()


def _positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 합니다")
    return number


class _LazyEmbedder:
    """BGE-M3 loaded on first use, so a rules-only or fully cached run never loads it."""

    def __init__(self, found):
        self._found, self._model = found, None

    def _load(self):
        if self._model is None:
            found = self._found
            if (not found.enabled or found.model is None or not Path(found.model).is_dir()
                    or not dense.library_available()):
                raise Failure("tagging", "dense_unavailable")
            try:
                self._model = dense.LocalEmbedder(found.model, found.device)
            except Exception as error:   # a broken model folder: the reason is the code, never the library text
                raise Failure("tagging", "dense_unavailable") from error
        return self._model

    @property
    def identity(self):
        return self._load().identity

    def encode(self, texts):
        return self._load().encode(texts)


def tag(args, events):
    from . import model_clients
    from .authorization import AccessScope, Identity, external_grade_path, grade_rank, read_external_block
    from .tagger import run_tagging
    from .web import load_approved

    # 2026-12-09: tags are only served through scoped views, so the command reads every grade by default.
    scope = AccessScope(Identity(principal_id(args.principal), grade=grade_rank(args.grade)), args.collection)
    try:
        approved = load_approved(args.approved)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Failure("tagging", "approved_list_invalid") from error
    model = None
    if args.provider and not args.dry_run:   # a dry run counts as if the model were external and calls nothing
        try:
            model = model_clients.from_environment(args.provider)
        except ValueError as error:
            raise Failure("tagging", "model_unavailable") from error
    found = dense.settings(args.db, model=args.dense_model, cache=args.dense_cache, device=args.dense_device)
    with Catalog(args.db) as catalog:
        listed = sorted(item.document_id for item in approved.values() if item.collection == args.collection)
        highest = Identity(scope.identity.principal, grade=grade_rank(GRADES[-1]))
        # Listed reports this principal could read at the highest grade but not at the chosen one (a count only).
        outside = (len(catalog.visible_versions(highest, args.collection, listed))
                   - len(catalog.visible_versions(scope.identity, args.collection, listed)))
        policy = external_grade_path(args.db, args.collection, scope.identity.principal)
        result = run_tagging(catalog, approved, scope, model=model, embedder=_LazyEmbedder(found),
                             external_block=read_external_block(policy),
                             cache_path=found.cache,
                             regenerate=args.regenerate_topics, retag=args.retag, novelty=args.novelty_threshold,
                             limit=args.limit, dry_run=args.dry_run,
                             add_topics=not getattr(args, "no_new_topics", False), events=events)
    return dict(result, grade=args.grade, outside_grade=outside)


def run(args, events):
    command = args.command
    # 2026-12-08: only `register` (a new catalog) and `restore` (its --db is the new copy) may make the file. Any other
    # command on a path that is not there fails, instead of creating an empty catalog and answering "nothing found".
    if command not in ("register","restore") and not args.db.is_file():
        raise Failure("storage","catalog_not_found")
    if command in ("register", "restore", "refresh-observations"):
        from . import document_harness
    if command in ("backup","restore"):
        with events.stage(command) as meta:
            result = (copy_catalog(args.db,args.output) if command=="backup"
                      else copy_catalog(args.backup,args.db,restore=True))
            meta.update(result)
        if command=="restore":
            # DEC-1: a restored catalog re-reads earlier adapter readings at once.
            with Catalog(args.db) as catalog:
                result = dict(result, observation_refresh=document_harness.refresh_stale_observations(catalog,events))
        return result
    if command=="tag":
        return tag(args,events)
    if command in ("register","search","dense-fill"):
        # BGE-M3 on when its model, library and cache are there (dense.py); the word search otherwise.
        options = ({"model": args.model, "cache": args.cache, "device": args.device}
                   if command=="dense-fill" else {})
        dense.start(dense.settings(args.db, **options))
    with Catalog(args.db) as catalog:
        if command=="dense-fill":
            report = dense.index_documents(catalog, None, events)
            if report["status"] != "ready":
                raise Failure("dense", report.get("error") or report["reason"])
            return dict(report, search={key: value for key, value in dense.status().items()
                                        if key in ("mode", "device", "model_path", "cache_path")})
        if command=="refresh-observations":
            return document_harness.refresh_stale_observations(catalog,events)
        if command=="measure-pictures":
            from .source_media import measure_stored_pictures
            return measure_stored_pictures(catalog,events)
        if command=="register":
            # 2026-12-09: --access-grade sets the grade; without it a new report is 1등급 and a re-registration
            # keeps the stored grade (document_harness.register_bytes reads a rank, or None).
            from .authorization import grade_rank
            args.access_grade = None if args.access_grade_id is None else grade_rank(args.access_grade_id)
            args.relationship = Relationship.from_fields(args.relation,args.related_document,args.provenance)
            result = document_harness.register(catalog,args,events)
            dense.index_documents(catalog,[result["document_id"]],events)
            return result
        if command=="search":
            return search(catalog,args,events)
        if command=="resolve":
            return resolve(catalog,args,events)
        if command=="catalog-show":
            return dict(catalog.catalog_entry(args.document_id))
        if command=="catalog-withdraw":
            # 2026-12-08: removes one document for good (a file registered by mistake, or one whose rights were
            # withdrawn). The id must be given twice; the event holds identifiers and counts only.
            with events.stage(command) as meta:
                if args.confirm != args.document_id:
                    raise Failure("catalog","withdraw_not_confirmed")
                # 2026-12-09: the page vectors only this document has go too (read before its pages are removed).
                from . import kure
                vector_keys = dense.document_keys(catalog, args.document_id)
                previews = kure.document_previews(catalog, args.document_id)
                result = catalog.withdraw(args.document_id)
                result["file_space"] = "reclaimed" if catalog.reclaim_space() else "not_reclaimed"
                cache = dense.settings(args.db, cache=getattr(args, "dense_cache", None)).cache
                result["vector_cache"] = dense.forget_vectors(cache, vector_keys)
                result["kure_cache"] = kure.forget_vectors(args.db, vector_keys, previews)
                copy = result.pop("upload_copy")
                if copy is not None:
                    # 2026-12-09: the copy kept in the web server's upload folder and its row in that folder's list
                    # go with the document.
                    from .web import forget_upload
                    result["upload_copy"] = forget_upload(*copy)
                meta.update(result)
            notes = ["카탈로그에서 이 문서를 지웠습니다."]
            if result["vector_cache"]["status"] == "cleaned":
                notes.append(f"벡터 캐시에서 이 문서 쪽의 벡터 {result['vector_cache']['removed']}개를 지웠습니다.")
            elif result["vector_cache"]["status"] == "not_cleaned":
                notes.append("벡터 캐시를 고치지 못해 이 문서 쪽의 벡터가 남아 있습니다(글 없이 해시 키와 벡터만). "
                             "서버를 멈추고 같은 명령을 다시 실행하세요.")
            notes.append("주제 목록의 AI 설명은 이 문서를 보고 쓴 내용을 담고 있을 수 있습니다(tag --regenerate-topics로 "
                         "다시 만듦). 이전에 만든 백업에도 이 문서가 남아 있습니다.")
            return dict(result,status="withdrawn",notice=" ".join(notes))
        with events.stage(command) as meta:
            if command=="catalog-meta":
                catalog.update_label(args.document_id,content_label(args.label))
            elif command=="catalog-policy":
                # 2026-12-08: the selectors are logged (identifiers, not content) so that a change made after a
                # backup can be applied again to a restored catalog.
                policy = DocumentPolicy.from_cli(args.allow,args.deny)
                catalog.set_policy(args.document_id,policy)
                meta.update(allow=sorted(policy.allow),deny=sorted(policy.deny))
            else:
                principal = principal_id(args.principal)
                meta.update(principal=principal,family_id=catalog.revoke_family(args.document_id,principal))
            work = asdict(Work(reused=1))
            meta.update(document_id=args.document_id,work=work)
        return {"status":"ready","document_id":args.document_id,"work":work}


def main():
    args = arguments()
    events = Events(args.events)
    work = document = None
    try:
        result = run(args,events)
    except Failure as error:
        stage, code = error.stage, error.code
        work = getattr(error,"work",None)
        document = getattr(error,"document_id",None)
    except PackageNotFoundError as error:
        stage, code = "extraction", "pdf_dependency_unavailable"
        work = getattr(error,"work",None)
    except sqlite3.Error as error:
        stage, code = "storage", "database_operation_failed"
        work = getattr(error,"work",None)
    except OSError:
        stage, code = "logging", "event_write_failed"
    else:
        print(json.dumps(result, ensure_ascii=False))
        return 0
    body = {"status":"failed","stage":stage,"error":code}
    if work is not None:
        body["work"] = work
    if document is not None:
        body["document_id"] = document   # 2026-12-08: which document a refusal is about (backup, withdraw)
    print(json.dumps(body))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
