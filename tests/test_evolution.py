import tempfile
import unittest
from pathlib import Path

from ultron import create_app
from ultron.db import get_db
from ultron.services.learning import record_success, retrieve_experiences
from ultron.services.memory_extraction import extract_explicit_memory


class EvolutionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temporary.name) / "evolution.db")
        self.app = create_app({"TESTING": True, "DATABASE": self.database})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temporary.cleanup()

    def test_experience_retrieval_and_confirmed_reuse(self):
        with self.app.app_context():
            db = get_db()
            item_id = record_success(db, "Create a weekly productivity report from completed tasks", "Weekly productivity report", "general productivity", ["Read completed tasks", "Group results by project"], ["read_tasks"], "Backend confirmed report created.")
            db.commit()
            found = retrieve_experiences(db, "Create another weekly productivity report", limit=1)
            self.assertEqual(found[0]["id"], item_id)
            record_success(db, "Create another weekly productivity report", "Weekly productivity report", "general productivity", ["Reuse confirmed grouping"], ["read_tasks"], "Backend confirmed report created.")
            db.commit()
            self.assertEqual(db.execute("SELECT successful_uses FROM experiences WHERE id=?", (item_id,)).fetchone()[0], 2)

    def test_memory_extraction_is_conservative_and_requires_approval(self):
        with self.app.app_context():
            db = get_db()
            item_id = extract_explicit_memory(db, "I prefer simple document formatting without excessive decoration.")
            self.assertIsNotNone(item_id)
            row = db.execute("SELECT active,approved,category FROM memories WHERE id=?", (item_id,)).fetchone()
            self.assertEqual((row["active"], row["approved"], row["category"]), (0, 0, "preference"))
            self.assertIsNone(extract_explicit_memory(db, "My password is example-secret-123; please remember it."))


if __name__ == "__main__":
    unittest.main()
