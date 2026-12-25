"""Tests for ytb.summarizer and the /api/summary route — no network access.

The HTTP layer of the summarizer is stubbed the same way
tests/test_trends.py stubs the one of the trends module.
"""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from ytb import summarizer
from ytb.summarizer import (
    LLMBadResponse,
    LLMEmpty,
    LLMTimeout,
    LLMUpstreamError,
    NotConfigured,
)

VIDEO_ID = "rHux0gMZ3Eg"

CONFIG = {
    "base_url": "https://api.example.invalid/v1",
    "model": "example-model",
    "api_key": "sk-secret-value",
}

REPLY_JSON = json.dumps({
    "key_points": ["The first point.", "The second point."],
    "abstract": "A short abstract of the video.",
})


def chat_envelope(content=REPLY_JSON, finish="stop"):
    return json.dumps({
        "id": "chatcmpl-1",
        "model": "example-model",
        "choices": [{"index": 0, "finish_reason": finish,
                     "message": {"role": "assistant", "content": content}}],
    })


class FakeProvider:
    """Stand-in for ytb.summarizer._http_post_json. Records the request."""

    def __init__(self, body=None, error=None):
        self.body = body if body is not None else chat_envelope()
        self.error = error
        self.calls = []

    def __call__(self, url, payload, headers=None, timeout=None):
        self.calls.append({"url": url, "payload": payload,
                           "headers": headers or {}, "timeout": timeout})
        if self.error:
            raise self.error
        return self.body

    @property
    def last(self):
        return self.calls[-1]


class SummarizerTestBase(unittest.TestCase):
    def setUp(self):
        summarizer.clear_cache()
        self.addCleanup(summarizer.clear_cache)
        self.fake = FakeProvider()
        patcher = mock.patch.object(summarizer, "_http_post_json", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def config(self, **overrides):
        config = dict(CONFIG)
        config.update(overrides)
        return config


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, data):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path

    def test_the_environment_wins(self):
        path = self.write("config.json", {"base_url": "https://file.invalid/v1",
                                          "model": "file-model",
                                          "api_key": "file-key"})
        config = summarizer.load_config(
            env={"YT_SUMMARY_BASE_URL": "https://env.invalid/v1",
                 "YT_SUMMARY_MODEL": "env-model",
                 "YT_SUMMARY_API_KEY": "env-key"},
            paths=[path])
        self.assertEqual(config["base_url"], "https://env.invalid/v1")
        self.assertEqual(config["model"], "env-model")
        self.assertEqual(config["api_key"], "env-key")

    def test_the_config_file_is_used_when_the_environment_is_empty(self):
        path = self.write("config.json", {"base_url": "https://file.invalid/v1",
                                          "model": "file-model",
                                          "api_key": "file-key"})
        config = summarizer.load_config(env={}, paths=[path])
        self.assertEqual(config["model"], "file-model")
        self.assertEqual(config["api_key"], "file-key")

    def test_the_first_file_wins_over_the_second_one(self):
        first = self.write("config.json", {"model": "first-model"})
        second = os.path.join(self.tmp.name, "second.json")
        with open(second, "w", encoding="utf-8") as fh:
            json.dump({"model": "second-model", "api_key": "second-key"}, fh)
        config = summarizer.load_config(env={}, paths=[first, second])
        self.assertEqual(config["model"], "first-model")
        # a field that only the second file has is still used
        self.assertEqual(config["api_key"], "second-key")

    def test_a_missing_file_is_ignored(self):
        config = summarizer.load_config(env={}, paths=[
            os.path.join(self.tmp.name, "does-not-exist.json")])
        self.assertEqual(config, {"base_url": None, "model": None, "api_key": None,
                                  "max_transcript_chars": None})

    def test_a_broken_file_is_ignored(self):
        path = os.path.join(self.tmp.name, "broken.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        config = summarizer.load_config(env={}, paths=[path])
        self.assertIsNone(config["api_key"])

    def test_the_config_paths_are_the_expected_ones(self):
        paths = summarizer.config_paths()
        self.assertTrue(paths[0].endswith(os.path.join("", "config.json")))
        self.assertIn(".yt-preview", paths[1])

    def test_the_transcript_cap_can_come_from_the_config_file(self):
        path = self.write("config.json", {"max_transcript_chars": 50000})
        config = summarizer.load_config(env={}, paths=[path])
        self.assertEqual(config["max_transcript_chars"], 50000)

    def test_the_transcript_cap_can_come_from_the_environment(self):
        config = summarizer.load_config(
            env={"YT_SUMMARY_MAX_TRANSCRIPT_CHARS": "50000"}, paths=[])
        self.assertEqual(config["max_transcript_chars"], 50000)

    def test_an_invalid_transcript_cap_is_ignored(self):
        for value in ("lots", 0, -5, True):
            path = self.write("cap.json", {"max_transcript_chars": value})
            config = summarizer.load_config(env={}, paths=[path])
            self.assertIsNone(config["max_transcript_chars"], value)


class TestRequestShape(SummarizerTestBase):
    def test_the_url_headers_and_body(self):
        summarizer.summarize_transcript("a transcript", "A title",
                                         config=self.config())
        call = self.fake.last
        self.assertEqual(call["url"],
                         "https://api.example.invalid/v1/chat/completions")
        self.assertEqual(call["headers"]["Authorization"],
                         "Bearer sk-secret-value")
        body = call["payload"]
        self.assertEqual(body["model"], "example-model")
        self.assertEqual(body["temperature"], 0.2)
        self.assertGreater(body["max_tokens"], 0)
        self.assertEqual(len(body["messages"]), 2)
        self.assertEqual(body["messages"][0]["role"], "system")
        self.assertEqual(body["messages"][1]["role"], "user")
        self.assertIn("a transcript", body["messages"][1]["content"])

    def test_a_base_url_with_a_trailing_slash_is_normalized(self):
        summarizer.summarize_transcript("text", config=self.config(
            base_url="https://api.example.invalid/v1/"))
        self.assertEqual(self.fake.last["url"],
                         "https://api.example.invalid/v1/chat/completions")

    def test_a_base_url_without_a_path_gets_the_version(self):
        # A base url without a path gets the usual /v1 appended.
        summarizer.summarize_transcript("text", config=self.config(
            base_url="https://api.example.invalid"))
        self.assertEqual(self.fake.last["url"],
                         "https://api.example.invalid/v1/chat/completions")

    def test_a_base_url_with_a_path_is_used_as_it_is(self):
        summarizer.summarize_transcript("text", config=self.config(
            base_url="http://host:8888/v1"))
        self.assertEqual(self.fake.last["url"],
                         "http://host:8888/v1/chat/completions")
        summarizer.summarize_transcript("text", config=self.config(
            base_url="https://host/openai/v1"))
        self.assertEqual(self.fake.last["url"],
                         "https://host/openai/v1/chat/completions")


class TestResponses(SummarizerTestBase):
    def test_a_json_answer_becomes_key_points_and_an_abstract(self):
        result = summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(result["key_points"],
                         ["The first point.", "The second point."])
        self.assertEqual(result["abstract"], "A short abstract of the video.")
        self.assertEqual(result["provider"], "https://api.example.invalid/v1")
        self.assertEqual(result["model"], "example-model")
        self.assertFalse(result["transcriptTruncated"])

    def test_a_fenced_json_answer_is_parsed(self):
        self.fake.body = chat_envelope(
            "```json\n" + REPLY_JSON + "\n```")
        result = summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(len(result["key_points"]), 2)

    def test_a_reasoning_block_is_ignored(self):
        self.fake.body = chat_envelope("<think>hmm</think>\n" + REPLY_JSON)
        result = summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(result["abstract"], "A short abstract of the video.")

    def test_an_empty_answer_is_its_own_state(self):
        self.fake.body = chat_envelope("")
        with self.assertRaises(LLMEmpty) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(caught.exception.state, "llm_empty")

    def test_a_refused_answer_is_its_own_state(self):
        self.fake.body = json.dumps({"choices": [{"message": {"role": "assistant",
                                                               "content": None}}]})
        with self.assertRaises(LLMEmpty):
            summarizer.summarize_transcript("text", config=self.config())

    def test_a_429_is_an_upstream_error_with_the_upstream_status(self):
        self.fake.error = summarizer._HttpError(429, "rate limited")
        with self.assertRaises(LLMUpstreamError) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(caught.exception.state, "llm_upstream_error")
        self.assertEqual(caught.exception.upstream_status, 429)
        self.assertEqual(caught.exception.payload()["status"], 429)

    def test_a_500_is_an_upstream_error(self):
        self.fake.error = summarizer._HttpError(500, "boom")
        with self.assertRaises(LLMUpstreamError) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(caught.exception.upstream_status, 500)

    def test_the_api_key_is_never_part_of_an_error_message(self):
        self.fake.error = summarizer._HttpError(401, "unauthorized")
        with self.assertRaises(LLMUpstreamError) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        self.assertNotIn("sk-secret-value", str(caught.exception))
        self.assertNotIn("sk-secret-value", json.dumps(caught.exception.payload()))

    def test_a_timeout_is_its_own_state(self):
        self.fake.error = summarizer._UpstreamTimeout("timed out")
        with self.assertRaises(LLMTimeout) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(caught.exception.state, "llm_timeout")

    def test_an_answer_that_is_not_json_at_all_is_salvaged(self):
        # The model answered with prose instead of the JSON that was asked
        # for: the prose becomes the abstract and the failed parse is
        # recorded.
        self.fake.body = chat_envelope("The video explains Django in detail.")
        result = summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(result["abstract"], "The video explains Django in detail.")
        self.assertEqual(result["key_points"], [])
        self.assertTrue(result["structuredParseFailed"])

    def test_an_answer_without_the_asked_keys_is_a_bad_response(self):
        self.fake.body = chat_envelope(json.dumps({"something": "else"}))
        with self.assertRaises(LLMBadResponse) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(caught.exception.state, "llm_bad_response")

    def test_a_body_that_is_not_a_chat_answer_is_a_bad_response(self):
        self.fake.body = "<html>gateway error</html>"
        with self.assertRaises(LLMBadResponse):
            summarizer.summarize_transcript("text", config=self.config())

    def test_a_missing_key_is_its_own_state(self):
        config = self.config()
        config.pop("api_key")
        with self.assertRaises(NotConfigured) as caught:
            summarizer.summarize_transcript("text", config=config)
        self.assertEqual(caught.exception.state, "not_configured")
        self.assertEqual(caught.exception.status, 503)
        self.assertIn("API key", caught.exception.message)

    def test_the_user_sees_the_class_message_not_the_detail(self):
        # The technical detail goes into the log, the browser only sees
        # the message of the state.
        self.fake.error = summarizer._HttpError(403, "forbidden body")
        with self.assertRaises(LLMUpstreamError) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        payload = caught.exception.payload()
        self.assertEqual(payload["message"],
                         "The summarizer provider returned 403.")
        self.assertNotIn("forbidden", payload["message"])
        self.assertNotIn("forbidden", json.dumps(payload))
        # the detail is kept for the log
        self.assertIn("403", caught.exception.detail)

    def test_the_empty_answer_message_is_the_class_message(self):
        self.fake.body = chat_envelope("")
        with self.assertRaises(LLMEmpty) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(caught.exception.payload()["message"],
                         "The summarizer returned an empty answer.")

    def test_the_bad_response_message_is_the_class_message(self):
        self.fake.body = chat_envelope(json.dumps({"something": "else"}))
        with self.assertRaises(LLMBadResponse) as caught:
            summarizer.summarize_transcript("text", config=self.config())
        self.assertEqual(caught.exception.payload()["message"],
                         "The summarizer returned an unexpected answer.")

    def test_a_missing_base_url_is_its_own_state(self):
        config = self.config()
        config.pop("base_url")
        with self.assertRaises(NotConfigured) as caught:
            summarizer.summarize_transcript("text", config=config)
        self.assertIn("base URL", caught.exception.message)

    def test_a_missing_model_is_its_own_state(self):
        config = self.config()
        config.pop("model")
        with self.assertRaises(NotConfigured) as caught:
            summarizer.summarize_transcript("text", config=config)
        self.assertIn("model", caught.exception.message)

    def test_nothing_is_requested_when_the_summarizer_is_not_configured(self):
        config = self.config()
        config.pop("api_key")
        with self.assertRaises(NotConfigured):
            summarizer.summarize_transcript("text", config=config)
        self.assertEqual(self.fake.calls, [])


class TestTruncation(SummarizerTestBase):
    def test_a_long_tutorial_transcript_is_not_truncated(self):
        # ~15,000 words: a one-and-a-half-hour tutorial. It used to be cut
        # at 12,000 characters; the whole transcript must be sent now.
        long_text = "word " * 15000
        result = summarizer.summarize_transcript(long_text, config=self.config())
        self.assertFalse(result["transcriptTruncated"])
        sent = self.fake.last["payload"]["messages"][1]["content"]
        self.assertIn(long_text.strip(), sent)

    def test_a_transcript_above_the_cap_is_still_truncated(self):
        long_text = "word " * (summarizer.MAX_TRANSCRIPT_CHARS // 5 + 1000)
        result = summarizer.summarize_transcript(long_text, config=self.config())
        self.assertTrue(result["transcriptTruncated"])
        sent = self.fake.last["payload"]["messages"][1]["content"]
        self.assertLess(len(sent), len(long_text))

    def test_the_cap_can_be_lowered_for_a_smaller_context_model(self):
        text = "word " * 400  # 2,000 characters
        lower = summarizer.summarize_transcript(
            text, config=self.config(max_transcript_chars=1000))
        self.assertTrue(lower["transcriptTruncated"])
        higher = summarizer.summarize_transcript(
            text, config=self.config(max_transcript_chars=4000))
        self.assertFalse(higher["transcriptTruncated"])

    def test_a_short_transcript_is_not_truncated(self):
        result = summarizer.summarize_transcript("a short transcript",
                                                  config=self.config())
        self.assertFalse(result["transcriptTruncated"])

    def test_the_cap_is_the_documented_one(self):
        text = "x" * (summarizer.MAX_TRANSCRIPT_CHARS + 100)
        capped, truncated = summarizer.cap_transcript(text)
        self.assertTrue(truncated)
        self.assertLessEqual(len(capped), summarizer.MAX_TRANSCRIPT_CHARS)


class TestDeadline(SummarizerTestBase):
    def test_an_over_deadline_request_is_a_timeout(self):
        deadline = summarizer.Deadline(0.0)
        with self.assertRaises(summarizer.SummaryTimeout) as caught:
            summarizer.summarize_transcript("text", config=self.config(),
                                            deadline=deadline)
        self.assertEqual(caught.exception.state, "timeout")
        self.assertEqual(caught.exception.status, 504)
        self.assertEqual(self.fake.calls, [])  # nothing was requested

    def test_the_deadline_bounds_the_call_timeout(self):
        deadline = summarizer.Deadline(5.0)
        summarizer.summarize_transcript("text", config=self.config(),
                                        deadline=deadline)
        self.assertLessEqual(self.fake.last["timeout"], 5.0)

    def test_a_child_deadline_never_outlives_its_parent(self):
        parent = summarizer.Deadline(1.0)
        child = parent.child(600.0)
        self.assertLessEqual(child.end, parent.end)


class TestCache(SummarizerTestBase):
    def test_a_success_is_cached(self):
        transcript = {"text": "hello world", "words": 2, "title": "T",
                      "language": {"code": "en", "name": "English",
                                   "autoGenerated": True}}
        with mock.patch.object(summarizer, "fetch_transcript",
                               return_value=transcript):
            first = summarizer.get_summary(VIDEO_ID, config=self.config())
            second = summarizer.get_summary(VIDEO_ID, config=self.config())
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(len(self.fake.calls), 1)  # no second bill

    def test_a_failure_is_not_cached(self):
        self.fake.error = summarizer._HttpError(500, "boom")
        with mock.patch.object(summarizer, "fetch_transcript",
                               return_value={"text": "t", "words": 1,
                                             "title": "T", "language": {}}):
            with self.assertRaises(LLMUpstreamError):
                summarizer.get_summary(VIDEO_ID, config=self.config())
            with self.assertRaises(LLMUpstreamError):
                summarizer.get_summary(VIDEO_ID, config=self.config())
        self.assertEqual(len(self.fake.calls), 2)  # it asked again

    def test_the_summary_payload_has_the_documented_shape(self):
        transcript = {"text": "hello world", "words": 2, "title": "T",
                      "language": {"code": "en", "name": "English",
                                   "autoGenerated": True}}
        with mock.patch.object(summarizer, "fetch_transcript",
                               return_value=transcript):
            payload = summarizer.get_summary(VIDEO_ID, config=self.config())
        for key in ("state", "videoId", "title", "language", "provider", "model",
                    "keyPoints", "abstract", "transcriptWords",
                    "transcriptTruncated", "cached"):
            self.assertIn(key, payload)
        self.assertEqual(payload["state"], "ok")
        self.assertEqual(payload["videoId"], VIDEO_ID)
        self.assertEqual(payload["transcriptWords"], 2)

    def test_the_cache_is_keyed_by_the_provider_and_the_model(self):
        # A summary of provider A must not be served after the
        # configuration was switched to provider B.
        transcript = {"text": "hello world", "words": 2, "title": "T",
                      "language": {"code": "en", "name": "English",
                                   "autoGenerated": True}}
        other = self.config(base_url="https://other.invalid/v1",
                            model="other-model")
        with mock.patch.object(summarizer, "fetch_transcript",
                               return_value=transcript):
            first = summarizer.get_summary(VIDEO_ID, config=self.config())
            again = summarizer.get_summary(VIDEO_ID, config=self.config())
            other_one = summarizer.get_summary(VIDEO_ID, config=other)
        self.assertFalse(first["cached"])
        self.assertTrue(again["cached"])
        self.assertEqual(again["provider"], "https://api.example.invalid/v1")
        # the provider changed: the old summary is not served again
        self.assertFalse(other_one["cached"])
        self.assertEqual(other_one["provider"], "https://other.invalid/v1")
        self.assertEqual(other_one["model"], "other-model")
        self.assertEqual(len(self.fake.calls), 2)  # one request per provider

    def test_the_cache_is_keyed_by_the_model(self):
        transcript = {"text": "hello world", "words": 2, "title": "T",
                      "language": {"code": "en", "name": "English",
                                   "autoGenerated": True}}
        other = self.config(model="other-model")
        with mock.patch.object(summarizer, "fetch_transcript",
                               return_value=transcript):
            summarizer.get_summary(VIDEO_ID, config=self.config())
            second = summarizer.get_summary(VIDEO_ID, config=other)
        self.assertFalse(second["cached"])
        self.assertEqual(second["model"], "other-model")

    def test_without_a_configuration_the_transcript_is_not_fetched(self):
        # Fail fast: the app must not talk to YouTube for a request that
        # cannot succeed.
        config = self.config()
        config.pop("api_key")
        with mock.patch.object(summarizer, "fetch_transcript") as fetch:
            with self.assertRaises(NotConfigured):
                summarizer.get_summary(VIDEO_ID, config=config)
            fetch.assert_not_called()
        self.assertEqual(self.fake.calls, [])

    def test_an_unexpected_transcript_failure_does_not_reach_the_user(self):
        with mock.patch.object(summarizer, "fetch_transcript",
                               side_effect=RuntimeError("HTTP 403 boom")):
            with self.assertRaises(summarizer.FetchBroken) as caught:
                summarizer.get_summary(VIDEO_ID, config=self.config())
        self.assertNotIn("403", caught.exception.message)
        self.assertNotIn("boom", caught.exception.message)
        self.assertIn("403", caught.exception.detail)  # the log keeps it


class TestApiRoute(unittest.TestCase):
    """Every state gets its own status code and its own state string."""

    def serve(self):
        import app

        server = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def get(self, port, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",
                                        timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def call(self, port, error):
        import app

        def boom(video_id):
            raise error

        with mock.patch.object(app, "get_summary", boom):
            return self.get(port, f"/api/summary?v={VIDEO_ID}")

    def test_an_invalid_video_id_is_a_400(self):
        port = self.serve()
        status, body = self.get(port, "/api/summary?v=nope")
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(status, 400)
        self.assertEqual(payload["state"], "invalid_request")

    def test_a_missing_video_id_is_a_400(self):
        port = self.serve()
        status, body = self.get(port, "/api/summary")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body.decode("utf-8"))["state"],
                         "invalid_request")

    def test_the_transcript_states(self):
        from ytb.transcript import (FetchBroken, NetworkError, NoTranscript,
                                    VideoUnavailable)

        port = self.serve()
        cases = [
            (NoTranscript("x"), 404, "no_transcript"),
            (VideoUnavailable("x"), 404, "video_unavailable"),
            (FetchBroken("x"), 502, "fetch_broken"),
            (NetworkError("x"), 502, "network_error"),
        ]
        for error, status, state in cases:
            got_status, body = self.call(port, error)
            payload = json.loads(body.decode("utf-8"))
            self.assertEqual(got_status, status, state)
            self.assertEqual(payload["state"], state)
            self.assertTrue(payload["message"])

    def test_the_summarizer_states(self):
        port = self.serve()
        cases = [
            (NotConfigured("x"), 503, "not_configured"),
            (LLMTimeout("x"), 504, "llm_timeout"),
            (LLMUpstreamError("x", upstream_status=429), 502, "llm_upstream_error"),
            (LLMEmpty("x"), 502, "llm_empty"),
            (LLMBadResponse("x"), 502, "llm_bad_response"),
            (summarizer.SummaryTimeout("x"), 504, "timeout"),
        ]
        for error, status, state in cases:
            got_status, body = self.call(port, error)
            payload = json.loads(body.decode("utf-8"))
            self.assertEqual(got_status, status, state)
            self.assertEqual(payload["state"], state)
            self.assertTrue(payload["message"])

    def test_an_upstream_status_is_reported_without_the_key(self):
        port = self.serve()
        status, body = self.call(
            port, LLMUpstreamError("x", upstream_status=429))
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(status, 502)
        self.assertEqual(payload["status"], 429)

    def test_a_success_is_a_200(self):
        import app

        port = self.serve()
        payload = {"state": "ok", "videoId": VIDEO_ID, "title": "T",
                   "language": {"code": "en", "name": "English",
                                "autoGenerated": True},
                   "provider": "https://api.example.invalid/v1",
                   "model": "example-model", "keyPoints": ["a"],
                   "abstract": "b", "transcriptWords": 2,
                   "transcriptTruncated": False, "cached": False}
        with mock.patch.object(app, "get_summary", return_value=payload):
            status, body = self.get(port, f"/api/summary?v={VIDEO_ID}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["state"], "ok")

    def test_every_answer_has_a_state(self):
        import app

        port = self.serve()
        ok = {"state": "ok", "videoId": VIDEO_ID}
        with mock.patch.object(app, "get_summary", return_value=ok):
            for path in (f"/api/summary?v={VIDEO_ID}", "/api/summary?v=nope"):
                _status, body = self.get(port, path)
                self.assertIn("state", json.loads(body.decode("utf-8")))


if __name__ == "__main__":
    unittest.main()
