import os
import tempfile
import unittest
from unittest import mock

from ultron import create_app


class SkillTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = {"TESTING": True, "DATABASE": os.path.join(folder.name, "test.db")}
        self.client = create_app(self.config).test_client()

    def chat(self, content, *replies):
        rounds = iter(replies)
        seen = []

        def fake(**kwargs):
            seen.append([dict(m) for m in kwargs["messages"]])
            yield next(rounds)

        conversation = self.client.post("/api/conversations", json={}).get_json()["id"]
        with mock.patch("ultron.services.ollama.stream_chat", fake):
            body = self.client.post(f"/api/conversations/{conversation}/stream", json={"content": content}).get_data(as_text=True)
        return body, seen

    def saved(self):
        return self.client.get("/api/skills").get_json()["skills"]

    def test_chat_manages_and_activates_skills(self):
        self.chat("Create a skill called ELI5 that explains simply",
                  '{"ultron_tool":"create_skill","arguments":{"name":"ELI5","instructions":"Explain like I am five."}}', "Saved /eli5.")
        self.assertEqual(self.saved()[0]["command"], "eli5")
        _, seen = self.chat("/eli5 gravity", "Things fall.")
        self.assertIn("Explain like I am five.", seen[0][0]["content"])
        self.assertTrue(seen[0][-1]["content"].startswith("gravity"))
        self.chat("Disable /eli5", '{"ultron_tool":"update_skill","arguments":{"skill":"eli5","enabled":false}}', "Disabled.")
        body, seen = self.chat("/eli5 gravity")
        self.assertIn("No enabled skill", body)
        self.assertEqual(seen, [])
        self.assertEqual(create_app(self.config).test_client().get("/api/skills").get_json()["skills"][0]["enabled"], 0)
        self.chat("Delete the eli5 skill", '{"ultron_tool":"delete_skill","arguments":{"skill":"eli5"}}', "Deleted.")
        self.assertEqual(self.saved(), [])

    def test_unsaved_change_is_not_reported_as_done(self):
        body, _ = self.chat("Create a skill for emails", "Done!", "Done!")
        self.assertIn("wasn't saved", body)

    def test_rest_api(self):
        data = {"name": "Short", "instructions": "Be brief."}
        self.assertEqual(self.client.post("/api/skills", json=data).status_code, 201)
        self.assertEqual(self.client.post("/api/skills", json=data).status_code, 400)
        self.assertEqual(self.client.delete("/api/skills/999").status_code, 404)
        self.assertEqual(self.client.get("/skills").status_code, 200)


if __name__ == "__main__":
    unittest.main()
