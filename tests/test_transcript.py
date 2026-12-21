"""Tests for ytb.transcript — no network access, the HTTP layer is stubbed.

The stubbing follows tests/test_trends.py: the module's own fetch helpers
are patched, the parsers are fed with fixture data.
"""

import json
import unittest
from unittest import mock

from ytb import transcript
from ytb.transcript import (
    KNOWN_CLIENTS,
    FetchBroken,
    NetworkError,
    NoTranscript,
    VideoUnavailable,
    parse_caption_xml,
    select_caption_track,
)


WATCH_PAGE = """<!DOCTYPE html><html><head>
<script>var ytcfg = {"INNERTUBE_API_KEY":"AIzaSyTESTKEY_1234567890"};</script>
</head><body></body></html>"""

CONSENT_PAGE = """<form action="https://consent.youtube.com/s" method="post">
<input type="hidden" name="v" value="cb.20240101-00-p0.en+FX+1">
</form>"""

CAPTION_XML = (
    '<?xml version="1.0" encoding="utf-8" ?><transcript>'
    '<text start="1.36" dur="1.68">hello &amp;#39;world&amp;#39;</text>'
    '<text start="3.04" dur="2.5">second cue</text>'
    "</transcript>"
)

# The same transcript in the srv3 format: <p t=… d=…> instead of <text …>.
SRV3_XML = (
    '<?xml version="1.0" encoding="utf-8" ?><transcript>'
    '<p t="1.36" d="1.68">hello &amp;#39;world&amp;#39;</p>'
    '<p t="3.04" d="2.5">second<br/>cue</p>'
    "</transcript>"
)


def track(lang, kind=None, name="Track"):
    entry = {
        "baseUrl": f"https://www.youtube.com/api/timedtext?v=abc&lang={lang}",
        "languageCode": lang,
        "name": {"runs": [{"text": name}]},
    }
    if kind:
        entry["kind"] = kind
    return entry


def player_response(tracks=None, status="OK", reason="", details=True, audio=None):
    body = {"playabilityStatus": {"status": status}}
    if reason:
        body["playabilityStatus"]["reason"] = reason
    if details:
        body["videoDetails"] = {"videoId": "rHux0gMZ3Eg",
                                "title": "Django Tutorial for Beginners"}
    if tracks is not None:
        tracklist = {"captionTracks": tracks}
        if audio is not None:
            tracklist["audioTracks"] = audio
        body["captions"] = {"playerCaptionsTracklistRenderer": tracklist}
    return body


class FakeHTTP:
    """Stand-in for the module's fetch helpers. Records every request."""

    def __init__(self, page=WATCH_PAGE, player=None, xml=CAPTION_XML,
                 page_error=None, player_error=None, xml_error=None):
        self.page = page
        self.player = player if player is not None else (lambda *a: player_response([track("en", "asr")]))
        self.xml = xml
        self.page_error = page_error
        self.player_error = player_error
        self.xml_error = xml_error
        self.get_calls = []
        self.post_calls = []

    def get(self, url, headers=None, timeout=None):
        self.get_calls.append((url, headers or {}))
        if "/watch" in url:
            if self.page_error:
                raise self.page_error
            return self.page
        if "/api/timedtext" in url:
            if self.xml_error:
                raise self.xml_error
            return self.xml
        raise AssertionError(f"unexpected GET {url}")

    def post(self, url, payload, headers=None, timeout=None):
        self.post_calls.append((url, payload, headers or {}))
        if self.player_error:
            raise self.player_error
        client = payload["context"]["client"]
        answer = self.player(client["clientName"], client["clientVersion"])
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, str):
            return answer
        return json.dumps(answer)

    @property
    def player_clients(self):
        return [(p[1]["context"]["client"]["clientName"],
                 p[1]["context"]["client"]["clientVersion"])
                for p in self.post_calls]


class TestCaptionXml(unittest.TestCase):
    def test_cue_text_is_unescaped_twice(self):
        # The caption text is entity-encoded twice ("&amp;#39;"), so one
        # round of unescaping is not enough.
        cues = parse_caption_xml(CAPTION_XML)
        self.assertEqual(cues[0]["text"], "hello 'world'")
        self.assertEqual(cues[1]["text"], "second cue")

    def test_timestamps_are_read(self):
        cues = parse_caption_xml(CAPTION_XML)
        self.assertAlmostEqual(cues[0]["start"], 1.36)
        self.assertAlmostEqual(cues[0]["duration"], 1.68)

    def test_newlines_become_spaces(self):
        xml = '<transcript><text start="0" dur="1">first\nsecond</text></transcript>'
        cues = parse_caption_xml(xml)
        self.assertEqual(cues[0]["text"], "first second")

    def test_an_empty_document_gives_no_cues(self):
        self.assertEqual(parse_caption_xml("<transcript></transcript>"), [])
        self.assertEqual(parse_caption_xml(""), [])

    def test_the_srv3_format_is_parsed(self):
        # srv3 uses <p t=… d=…> instead of <text start=… dur=…>.
        cues = parse_caption_xml(SRV3_XML)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]["text"], "hello 'world'")
        self.assertAlmostEqual(cues[0]["start"], 1.36)
        self.assertAlmostEqual(cues[0]["duration"], 1.68)
        # a line break inside a cue becomes a space
        self.assertEqual(cues[1]["text"], "second cue")

    def test_the_speaker_tags_are_stripped(self):
        # <s> marks a speaker change in the srv3 format: it is not text.
        xml = '<transcript><p t="1" d="2">hello <s>world</s></p></transcript>'
        cues = parse_caption_xml(xml)
        self.assertNotIn("<s>", cues[0]["text"])
        self.assertNotIn("</s>", cues[0]["text"])
        self.assertEqual(cues[0]["text"], "hello world")

    def test_garbage_gives_no_cues(self):
        self.assertEqual(parse_caption_xml("<html>not a transcript</html>"), [])


class TestTrackSelection(unittest.TestCase):
    def test_the_default_index_wins_over_the_order(self):
        # The track list is not ordered by relevance: track 0 is Albanian
        # while English sits at index 10.
        tracks = [track("sq", name="Albanian")] + [track("de", name="German")] * 9
        tracks.append(track("en", "asr", "English (auto-generated)"))
        tracklist = {
            "captionTracks": tracks,
            "audioTracks": [{"audioTrackId": "sq.1",
                             "defaultCaptionTrackIndex": 0,
                             "captionTrackIndices": [0]}],
        }
        chosen = select_caption_track(tracklist)
        self.assertEqual(chosen["languageCode"], "sq")

    def test_english_is_used_when_there_is_no_default_index(self):
        tracks = [track("sq"), track("de"), track("en", "asr")]
        tracklist = {"captionTracks": tracks}
        chosen = select_caption_track(tracklist)
        self.assertEqual(chosen["languageCode"], "en")

    def test_the_first_track_is_used_when_there_is_no_english(self):
        tracks = [track("de"), track("fr")]
        chosen = select_caption_track({"captionTracks": tracks})
        self.assertEqual(chosen["languageCode"], "de")

    def test_a_manual_track_wins_over_an_auto_generated_one(self):
        tracks = [track("en", "asr", "English (auto-generated)"),
                  track("en", None, "English")]
        tracklist = {"captionTracks": tracks,
                     "audioTracks": [{"defaultCaptionTrackIndex": 0}]}
        chosen = select_caption_track(tracklist)
        self.assertEqual(chosen["languageCode"], "en")
        self.assertNotIn("kind", chosen)  # the manual track has no "asr"

    def test_an_auto_generated_track_is_used_when_it_is_the_only_one(self):
        tracks = [track("en", "asr")]
        chosen = select_caption_track({"captionTracks": tracks})
        self.assertEqual(chosen["kind"], "asr")

    def test_no_tracks_gives_nothing(self):
        self.assertIsNone(select_caption_track({"captionTracks": []}))

    def test_the_language_is_reported(self):
        tracks = [track("en", "asr", "English (auto-generated)")]
        language = transcript.track_language(tracks[0])
        self.assertEqual(language["code"], "en")
        self.assertEqual(language["name"], "English (auto-generated)")
        self.assertTrue(language["autoGenerated"])


class TestPlayerResponse(unittest.TestCase):
    def test_a_track_list_is_found(self):
        verdict = transcript._classify_player(
            player_response([track("en", "asr")]))
        self.assertEqual(verdict["kind"], "ok")

    def test_no_captions_key_on_a_playable_video_means_no_transcript(self):
        verdict = transcript._classify_player(player_response(tracks=None))
        self.assertEqual(verdict["kind"], "no_transcript")

    def test_an_empty_track_list_means_no_transcript(self):
        verdict = transcript._classify_player(player_response(tracks=[]))
        self.assertEqual(verdict["kind"], "no_transcript")

    def test_an_unavailable_video_is_its_own_state(self):
        verdict = transcript._classify_player(
            player_response(tracks=None, status="ERROR",
                            reason="This video is unavailable", details=False))
        self.assertEqual(verdict["kind"], "unavailable")

    def test_another_player_error_is_broken_not_unavailable(self):
        verdict = transcript._classify_player(
            player_response(tracks=None, status="ERROR",
                            reason="Something else went wrong", details=False))
        self.assertEqual(verdict["kind"], "broken")

    def test_an_ok_response_without_video_details_is_broken(self):
        verdict = transcript._classify_player(
            player_response(tracks=None, status="OK", details=False))
        self.assertEqual(verdict["kind"], "broken")

    def test_a_login_required_bot_check_is_not_the_videos_fault(self):
        # A bot check says nothing about the video, so it stays "broken"
        # and never "this video is not available".
        verdict = transcript._classify_player(
            player_response(tracks=None, status="LOGIN_REQUIRED",
                            reason="Sign in to confirm you're not a bot",
                            details=False))
        self.assertEqual(verdict["kind"], "broken")

    def test_a_private_video_is_unavailable(self):
        verdict = transcript._classify_player(
            player_response(tracks=None, status="ERROR",
                            reason="This video is private.", details=False))
        self.assertEqual(verdict["kind"], "unavailable")

    def test_an_unplayable_private_video_is_unavailable(self):
        # YouTube answers private / age-restricted / members-only videos
        # with UNPLAYABLE or LOGIN_REQUIRED, not only with ERROR.
        for status in ("UNPLAYABLE", "LOGIN_REQUIRED"):
            verdict = transcript._classify_player(
                player_response(tracks=None, status=status,
                                reason="This video is private.", details=False))
            self.assertEqual(verdict["kind"], "unavailable", status)

    def test_an_age_restricted_video_is_unavailable(self):
        verdict = transcript._classify_player(
            player_response(tracks=None, status="LOGIN_REQUIRED",
                            reason="Sign in to confirm your age",
                            details=False))
        self.assertEqual(verdict["kind"], "unavailable")

    def test_a_members_only_video_is_unavailable(self):
        verdict = transcript._classify_player(
            player_response(tracks=None, status="UNPLAYABLE",
                            reason="Join this channel to get access to members-only "
                                   "content", details=False))
        self.assertEqual(verdict["kind"], "unavailable")


class TranscriptTestBase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeHTTP()
        patcher_get = mock.patch.object(transcript, "_http_get", self.fake.get)
        patcher_post = mock.patch.object(transcript, "_http_post_json", self.fake.post)
        patcher_get.start()
        patcher_post.start()
        self.addCleanup(patcher_get.stop)
        self.addCleanup(patcher_post.stop)


class TestFetchTranscript(TranscriptTestBase):
    def test_a_transcript_is_fetched(self):
        result = transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertIn("hello 'world'", result["text"])
        self.assertEqual(result["words"], 4)
        self.assertEqual(result["language"]["code"], "en")
        self.assertTrue(result["language"]["autoGenerated"])
        self.assertEqual(result["title"], "Django Tutorial for Beginners")

    def test_every_known_good_client_is_tried_in_order(self):
        transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(self.fake.player_clients[0], KNOWN_CLIENTS[0])

    def test_a_retired_client_is_skipped(self):
        # The first client answers HTTP 400 (a retired client version),
        # the second one works.
        calls = {"n": 0}

        def player(client_name, client_version):
            calls["n"] += 1
            if calls["n"] == 1:
                return transcript._HttpError(400, "bad request")
            return player_response([track("en", "asr")])

        self.fake.player = player
        result = transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertIn("hello", result["text"])
        self.assertEqual(len(self.fake.post_calls), 2)

    def test_every_client_failing_is_the_broken_fetch_state(self):
        self.fake.player = lambda *a: transcript._HttpError(400, "bad request")
        with self.assertRaises(FetchBroken) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "fetch_broken")
        self.assertEqual(len(self.fake.post_calls), len(KNOWN_CLIENTS))

    def test_a_malformed_player_response_is_the_broken_fetch_state(self):
        self.fake.player = lambda *a: "not json at all"
        with self.assertRaises(FetchBroken):
            transcript.fetch_transcript("rHux0gMZ3Eg")

    def test_a_video_without_captions_has_no_transcript(self):
        self.fake.player = lambda *a: player_response(tracks=None)
        with self.assertRaises(NoTranscript) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "no_transcript")

    def test_an_unavailable_video_is_its_own_state(self):
        self.fake.player = lambda *a: player_response(
            tracks=None, status="ERROR", reason="This video is unavailable",
            details=False)
        with self.assertRaises(VideoUnavailable) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "video_unavailable")

    def test_an_unplayable_private_video_is_its_own_state(self):
        self.fake.player = lambda *a: player_response(
            tracks=None, status="UNPLAYABLE", reason="This video is private.",
            details=False)
        with self.assertRaises(VideoUnavailable) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "video_unavailable")

    def test_one_client_saying_unavailable_does_not_win(self):
        # A retired client answers "this video is unavailable" for
        # everything. When another client answers with a playable
        # response, that response wins.
        calls = {"n": 0}

        def player(client_name, client_version):
            calls["n"] += 1
            if calls["n"] == 1:
                return player_response(tracks=None, status="ERROR",
                                       reason="This video is unavailable",
                                       details=False)
            return player_response([track("en", "asr")])

        self.fake.player = player
        result = transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertIn("hello", result["text"])

    def test_an_unavailable_client_contradicted_by_another_one_is_broken(self):
        # The opposite case: one client says "unavailable", another one
        # answers with a player response that says something else. The
        # video is then not declared gone.
        calls = {"n": 0}

        def player(client_name, client_version):
            calls["n"] += 1
            if calls["n"] == 1:
                return player_response(tracks=None, status="ERROR",
                                       reason="This video is unavailable",
                                       details=False)
            return player_response(tracks=None, status="LOGIN_REQUIRED",
                                   reason="Sign in to confirm you're not a bot",
                                   details=False)

        self.fake.player = player
        with self.assertRaises(FetchBroken) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "fetch_broken")

    def test_an_unavailable_client_with_a_transport_failure_is_broken(self):
        # A retired client version answers HTTP 400 and a broken one
        # answers with a body that cannot be read: neither of them says
        # anything about the video, so they must not let the "unavailable"
        # of a single client decide the state.
        calls = {"n": 0}

        def player(client_name, client_version):
            calls["n"] += 1
            if calls["n"] == 1:
                return player_response(tracks=None, status="ERROR",
                                       reason="This video is unavailable",
                                       details=False)
            if calls["n"] == 2:
                return transcript._HttpError(400, "bad request")
            return "not json at all"

        self.fake.player = player
        with self.assertRaises(FetchBroken) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "fetch_broken")

    def test_every_client_that_answers_must_agree_for_video_unavailable(self):
        # All clients say the same thing: only then it is the video.
        self.fake.player = lambda *a: player_response(
            tracks=None, status="ERROR", reason="This video is unavailable",
            details=False)
        with self.assertRaises(VideoUnavailable) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "video_unavailable")

    def test_a_network_error_is_its_own_state(self):
        self.fake.player_error = transcript.NetworkError("boom")
        with self.assertRaises(NetworkError) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "network_error")

    def test_a_missing_api_key_is_the_broken_fetch_state(self):
        self.fake.page = "<html>no key here</html>"
        with self.assertRaises(FetchBroken):
            transcript.fetch_transcript("rHux0gMZ3Eg")

    def test_an_empty_caption_body_is_a_broken_fetch_not_no_transcript(self):
        # The video HAS a caption track, but the download carried no cue
        # (the timedtext urls answer 200 with an empty body). That must
        # never be reported as "this video has no transcript".
        self.fake.xml = "<transcript></transcript>"
        with self.assertRaises(FetchBroken) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "fetch_broken")

    def test_an_empty_caption_body_is_not_cached_as_a_result(self):
        self.fake.xml = ""
        with self.assertRaises(FetchBroken):
            transcript.fetch_transcript("rHux0gMZ3Eg")

    def test_a_failed_caption_download_is_a_broken_fetch(self):
        self.fake.xml_error = transcript._HttpError(403, "forbidden")
        with self.assertRaises(FetchBroken) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertEqual(caught.exception.state, "fetch_broken")

    def test_the_srv3_format_is_fetched_and_parsed(self):
        self.fake.xml = SRV3_XML
        result = transcript.fetch_transcript("rHux0gMZ3Eg")
        self.assertIn("hello 'world'", result["text"])
        self.assertIn("second cue", result["text"])

    def test_the_format_parameter_is_stripped_in_any_shape(self):
        for fmt in ("srv3", "SRV3", "srv1", "vtt", "json3"):
            url = f"https://www.youtube.com/api/timedtext?v=abc&lang=en&fmt={fmt}"
            self.assertNotIn("fmt=", transcript._caption_url(url), fmt)
        # a format parameter in the middle of the url is dropped as well
        url = "https://www.youtube.com/api/timedtext?v=abc&fmt=srv3&lang=en"
        self.assertEqual(transcript._caption_url(url),
                         "https://www.youtube.com/api/timedtext?v=abc&lang=en")

    def test_a_leading_format_parameter_is_stripped(self):
        # The format parameter can be the first one of the query.
        url = "https://www.youtube.com/api/timedtext?fmt=srv3&v=abc&lang=en"
        self.assertEqual(transcript._caption_url(url),
                         "https://www.youtube.com/api/timedtext?v=abc&lang=en")
        self.assertEqual(
            transcript._caption_url("https://x/timedtext?FMT=SRV3"),
            "https://x/timedtext")
        self.assertEqual(
            transcript._caption_url("https://x/timedtext?FMT=SRV3&v=1"),
            "https://x/timedtext?v=1")

    def test_the_consent_page_is_answered_with_the_consent_cookie(self):
        self.fake.page = CONSENT_PAGE
        self.assertRaises(Exception, transcript.fetch_transcript, "rHux0gMZ3Eg")
        self.assertEqual(len(self.fake.get_calls), 2)
        _url, headers = self.fake.get_calls[1]
        self.assertIn("CONSENT=YES+", headers.get("Cookie", ""))

    def test_an_invalid_video_id_is_rejected(self):
        with self.assertRaises(transcript.InvalidVideoId):
            transcript.fetch_transcript("not-an-id")

    def test_an_over_deadline_request_is_a_timeout(self):
        # The whole request has one budget: when it is over the request
        # stops with a timeout state and not with a generic failure.
        deadline = transcript.Deadline(0.0)
        with self.assertRaises(transcript.DeadlineExceeded) as caught:
            transcript.fetch_transcript("rHux0gMZ3Eg", deadline=deadline)
        self.assertEqual(caught.exception.state, "timeout")
        self.assertEqual(caught.exception.status, 504)
        self.assertEqual(self.fake.get_calls, [])

    def test_the_srv3_format_is_dropped_from_the_caption_url(self):
        self.fake.player = lambda *a: player_response([{
            "baseUrl": "https://www.youtube.com/api/timedtext?v=abc&lang=en&fmt=srv3",
            "languageCode": "en",
            "name": {"runs": [{"text": "English"}]},
        }])
        transcript.fetch_transcript("rHux0gMZ3Eg")
        caption_calls = [u for u, _ in self.fake.get_calls if "timedtext" in u]
        self.assertTrue(caption_calls)
        self.assertNotIn("fmt=srv3", caption_calls[0])


class TestStates(unittest.TestCase):
    def test_every_state_has_its_own_name_message_and_status(self):
        expected = {
            NoTranscript: ("no_transcript", 404),
            VideoUnavailable: ("video_unavailable", 404),
            FetchBroken: ("fetch_broken", 502),
            NetworkError: ("network_error", 502),
            transcript.DeadlineExceeded: ("timeout", 504),
            transcript.InvalidVideoId: ("invalid_request", 400),
        }
        for error, (state, status) in expected.items():
            self.assertEqual(error.state, state)
            self.assertEqual(error.status, status)
            self.assertTrue(error.message)

    def test_the_states_are_all_different(self):
        states = {NoTranscript.state, VideoUnavailable.state, FetchBroken.state,
                  NetworkError.state, transcript.DeadlineExceeded.state}
        self.assertEqual(len(states), 5)

    def test_the_user_message_is_the_class_message(self):
        # The technical detail goes into the log, the user only sees the
        # message of the state.
        error = FetchBroken("the caption track carried no cue")
        self.assertEqual(error.message,
                         "The transcript fetch is currently broken - YouTube "
                         "may have changed something.")
        self.assertEqual(error.detail, "the caption track carried no cue")


if __name__ == "__main__":
    unittest.main()
