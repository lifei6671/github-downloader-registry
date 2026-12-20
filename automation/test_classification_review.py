import unittest
from classification import classify
from classification_review import feedback
from policy import load


class FeedbackTests(unittest.TestCase):
    def test_record_and_summarize(self):
        cfg = load()["classification"]

        def example(rid, topics, description, shadow=False):
            sample = dict(name="test/tool", topics=topics, description=description)
            result = classify(cfg, sample)
            item = dict(id=rid, metadata=sample, classification=result)
            if shadow:
                item.update(shadow=result, classification=dict(category="legacy"))
            return item

        reports = [
            dict(identity=dict(policy="new"), observed=3, decisions=[
                example("1", ["cli", "some-topic"], "View images", True),
                example("2", ["some-topic"], "JSON processor"),
                example("3", ["turn"], "TURN server"),
                example("4", ["sync"], "Sync files"),
                example("5", ["some-topic"], "View images")]),
            dict(identity=dict(policy="old"), observed=2, decisions=[
                example("1", ["file-sync"], "Old")])]
        reviews = {"1": dict(category_id="design", phrases=["View images"]),
                   "2": dict(category_id="development"), "3": dict(category_id="video"),
                   "4": dict(category_id="transfer"), "5": dict(category_id="design")}
        result = feedback(reports, reviews)
        self.assertEqual(result["counts"], dict(unresolved=2, suggested=1, wrong=1, correct=1))
        self.assertEqual(result["candidates"][0], dict(category_id="design", kind="unused_topic",
                                                       term="some-topic", count=2))
        self.assertEqual(result["records"][0]["policy"], "new")
        self.assertEqual(result["records"][0]["metadata"]["description"], "View images")
        self.assertEqual(result["records"][0]["unused_topics"], ["some-topic"])
        self.assertEqual(result["records"][2]["decision"]["rule"], "P2")
        reports[1]["observed"] = 4
        with self.assertRaisesRegex(ValueError, "mixed discovery policies"):
            feedback(reports, reviews)
        reports[1]["observed"] = 2
        for key, review in [("1", dict(category_id="fake")), ("9", reviews["1"]),
                            ("2", reviews["1"])]:
            with self.assertRaises(ValueError):
                feedback(reports, {key: review})
