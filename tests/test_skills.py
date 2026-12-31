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

    LIE = "Done! I have already created the skill."

    def test_chat_manages_skills_with_an_unreliable_model(self):
        for request in ("Create a skill called ELI5 that explains simply", "I need a skill for writing polite emails",
                        "can you make me a new skill to translate into Indonesian", "buatkan skill untuk merangkum teks"):
            body, _ = self.chat(request, self.LIE)
            self.assertIn("Saved the skill", body)
        self.assertEqual(len(self.saved()), 4)
        self.chat("Disable /eli5")
        self.assertEqual([s["enabled"] for s in self.saved() if s["command"] == "eli5"], [0])
        self.chat("Delete the eli5 skill")
        self.assertEqual(len(self.saved()), 3)

    def test_false_success_claim_is_replaced(self):
        body, _ = self.chat("Is my skill ready?", self.LIE)
        self.assertIn("change any skill", body.split("event: done")[1])
        self.assertEqual(self.saved(), [])

    def test_activation_sends_instructions_with_the_message(self):
        self.client.post("/api/skills", json={"name": "Pirate", "instructions": "Talk like a pirate."})
        for text in ("/pirate make a meeting event sound fun", "/pirate: hello", "/pirate"):
            body, seen = self.chat(text, "Arr!")
            self.assertEqual(len(seen), 1)
            self.assertIn("Talk like a pirate.", seen[0][-1]["content"])
            self.assertIn("Arr!", body.split("event: done")[1])
        self.assertIn("No enabled skill", self.chat("/pirat hello")[0])

    def test_rest_api(self):
        data = {"name": "Short", "instructions": "Be brief."}
        self.assertEqual(self.client.post("/api/skills", json=data).status_code, 201)
        self.assertEqual(self.client.post("/api/skills", json=data).status_code, 400)
        self.assertEqual(self.client.delete("/api/skills/999").status_code, 404)
        self.assertEqual(self.client.get("/skills").status_code, 200)


if __name__ == "__main__":
    unittest.main()
