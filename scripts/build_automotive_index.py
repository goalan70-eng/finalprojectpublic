"""Build a portable KURE cache from pinned demo PDFs in a fresh, private workspace."""

from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from research_harness import cpu_budget
    cpu_budget.configure()
    from research_harness import demo_index, kure, web
    from research_harness.domain.adjudication import visible_evidence
    from research_harness.storage import Catalog

    os.environ["AKASHA_GUEST_MODE"] = "desktop"
    with TemporaryDirectory() as tmp:
        args = web.parse_server_args(__doc__, [
            "--guest-root", tmp, "--ui-dir", str(ROOT / "ui"), "--port", "0",
            "--no-dense", "--topic-recommendations", "--topic-discovery", "--prepare-demo",
        ])
        # No HTTP serving loop or external reader. The export can only see this new preset.
        with web.server(args) as http:
            token = http.accounts.session(None)
            with http.accounts.lease(token) as guest:
                app = guest.app
                with app.memory.active(), Catalog(app.db) as catalog:
                    rows = [visible_evidence(row) for row in catalog.ready_evidence(list(app.current_versions(catalog)))]
                    vectors = kure.ready_vectors(kure.cache_path(app.db), rows)
                    if not vectors or len(vectors) != len(rows):
                        raise ValueError("Incomplete demo page vectors")
                    print(f"Saved {len(vectors)} page vectors to {demo_index.save(vectors)}")


if __name__ == "__main__":
    main()
