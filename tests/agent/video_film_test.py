"""A film from designed pictures (video/film.py): the storyboard, the person's agreement, what is made and what is never made
twice. No service: the client's functions are faked."""
import asyncio
import json
import types
from pathlib import Path

import pytest

from cycls._agent import video
from cycls._agent.video import contract, film, files
from cycls._agent.video import run as vrun
from cycls._agent.video.tool import VIDEO_HEARD, VIDEO_PROMPT, video_tool

SEE = "The long beak of an aged brass dallah pours light gold coffee into a small white cup on a stone ledge, dark wall far behind."
STYLE = "A Najdi house, late afternoon; one hard low sun through a small opening, deep warm shadow; gold, ochre, near black; 85mm macro."
BOARD = {"action": "film", "name": "dalla", "agreed": "yes, AI pictures are fine with me", "style": STYLE, "type": "heritage", "sound": "gulf", "music": "calm middle-eastern",
         "shots": [{"id": "pour", "see": SEE, "word": "*ه*يف", "line": "نذوقها قبلك", "steam": True, "pour": True},
                   {"id": "spice", "see": SEE + " Cardamom falls.", "move": "drift"},
                   {"id": "guest", "see": SEE + " A hand offers it.", "word": "*ض*يف", "line": "وأوّلها لك", "move": "offer"},
                   {"id": "end", "see": SEE + " The dallah alone, whole."}],
         "end": {"name": "دلّة", "line": "اطلبها من", "link": "dalla.sa"}}


class Service:
    """The door: pictures, moves and films made at once, each counted; `fail` and `slow` name the shots that are not."""

    def __init__(self, monkeypatch):
        self.pictures, self.moves, self.built, self.fail, self.slow, self.n, self.gone = [], [], [], {}, set(), 0, False
        self.done, self.keys, self.lost = {}, {}, set()
        for name, mine in (("make_picture", "picture"), ("move_picture", "move"), ("build_film", "film"), ("wait", "wait"), ("fetch", "fetch"), ("submit", "submit")):
            monkeypatch.setattr(video, name, getattr(self, mine))
        monkeypatch.setattr(video, "offered", lambda ws: True)
        contract.reset()
        contract._cache.update(at=10 ** 12, value={"text": "C", "version": "v5", "pictures": True, "fonts": [], "formats": {}, "data": {"music": [
            {"id": "calm-track", "mood": ["calm", "middle-eastern"], "bpm": 80, "beat": {"every": 0.75}, "starts": [0.1, 36.0], "duration": 180, "title": "Calm"},
            {"id": "loud-track", "mood": ["upbeat"], "bpm": 128, "beat": {"every": 0.47}, "starts": [0.2], "duration": 180, "title": "Loud"}]}})
        monkeypatch.setattr(contract.time, "monotonic", lambda: 10 ** 12)

    async def picture(self, ws, see, style, size, *, words=True, like=None, like_file=None, product=None, key=None):
        if like and like in self.lost:
            raise video.Gone("restarted")
        if key in self.keys:                      # as the door does: one key, one picture
            return {"token": self.keys[key]}
        self.n += 1
        t = self.keys[key] = f"pic{self.n}"
        self.pictures.append({"see": see, "size": size, "words": words, "like": like, "like_file": like_file, "product": product, "token": t, "key": key})
        self.done[t] = {"state": "done", "kind": "picture", "picture": {"cost": 0.062, "tries": 1, "note": ""}}
        for part, why in self.fail.items():
            if part in see:
                self.done[t] = {"state": "failed", "error": why}
        return {"token": t}

    async def move(self, ws, size, params, *, picture=None, file=None, key=None):
        if self.gone and picture:
            self.gone = False
            raise video.Gone("restarted")
        self.n += 1
        t = f"mov{self.n}"
        self.moves.append({"size": size, "picture": picture, "file": file, **params})
        self.done[t] = {"state": "done", "kind": "move", "sha": "a" * 64, "shot": {"seconds": params["seconds"], "quiet": {"w": 36}, "facts": {"accent": "#da9a4b"}}}
        return {"token": t}

    async def film(self, ws, story, shots, *, plan=False):
        if plan:
            return {"beats": [4, 2, 4, 5][:len(shots)], "beat": 0.75, "lengths": [3.0, 1.5, 3.0, 3.75][:len(shots)]}
        self.built.append((story, shots))
        return {"html": '<!doctype html><html lang="ar"><body><div id="root" data-pictures="ai" data-width="1080" data-height="1920" data-duration="11.25">x</div></body></html>',
                "seconds": 11.25, "beats": [4, 2, 4, 5], "placed": [{"word": "هيف", "behind": True}]}

    async def wait(self, ws, token, budget):
        return {"state": "pending"} if token in self.slow else self.done[token]

    async def fetch(self, ws, token, dest, scratch, what="video"):
        data = {"picture": b"\xff\xd8\xff" + token.encode(), "plate": b"mp4" + token.encode(), "front": b"RIFF" + token.encode()}[what]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return len(data)

    async def submit(self, *a, **kw):
        raise video.OverAllowance("No GPU in this test.")


@pytest.fixture()
def svc(monkeypatch):
    monkeypatch.setenv("VIDEO_URL", "https://video.test")
    monkeypatch.setenv("VIDEO_SECRET", "k" * 40)
    monkeypatch.setenv("VIDEO_ORGS", "*")
    s = Service(monkeypatch)
    yield s
    contract.reset()


def run(inp, root, heard=None, chat="c1"):
    ws = types.SimpleNamespace(root=root, subject="org1:user1", ws=None)
    token = VIDEO_HEARD.set(heard)
    try:
        out = asyncio.run(vrun._exec_video(inp, ws, types.SimpleNamespace(chat_id=chat)))
    finally:
        VIDEO_HEARD.reset(token)
    if isinstance(out, dict):
        m = out["_model"]
        return m if isinstance(m, str) else "\n".join(b.get("text", "") for b in m)
    return out


def test_a_storyboard_becomes_a_film_and_its_first_picture_leads(svc, tmp_path):
    out = run(BOARD, tmp_path)
    assert out.startswith("Made the film videos/dalla.video.html from 4 designed pictures")
    assert len(svc.pictures) == 4 and svc.pictures[0]["like"] is None and all(p["like"] == "pic1" for p in svc.pictures[1:])
    assert [p["words"] for p in svc.pictures] == [True, False, True, True] and svc.pictures[0]["size"] == (1080, 1920)
    by = {m["picture"]: m for m in svc.moves}
    assert len(by) == 4 and any(m["pour"] and m["steam"] and m["move"] == "still" for m in svc.moves)
    story, shots = svc.built[0]
    assert story["music"] == {"id": "calm-track", "start": 36.0, "beat": 0.75, "title": "Calm"} and story["width"] == 1080
    assert [s["id"] for s in shots] == ["pour", "spice", "guest", "end"] and shots[-1]["end"] and shots[-1]["move"] == "reveal"
    assert shots[0]["file"] == "videos/footage/dalla-pour.mp4" and shots[0]["accent"] == "#da9a4b" and shots[0]["word"] == "*ه*يف"
    for rel in ("videos/film/dalla-pour.jpg", "videos/film/dalla-pour-front.webp", "videos/footage/dalla-end.mp4", "videos/dalla.video.html"):
        assert (tmp_path / rel).is_file(), rel
    assert "AI-made" in out and "$0.25" in out and "Behind what stands in front: هيف" in out


def test_nothing_is_made_twice_and_a_changed_word_makes_no_picture(svc, tmp_path):
    run(BOARD, tmp_path)
    run(BOARD, tmp_path)
    assert len(svc.pictures) == 4 and len(svc.moves) == 4 and len(svc.built) == 2
    again = json.loads(json.dumps(BOARD))
    again["shots"][0]["line"] = "أول فنجال"
    run(again, tmp_path)
    assert len(svc.pictures) == 4 and len(svc.moves) == 4 and svc.built[-1][1][0]["line"] == "أول فنجال"
    again["shots"][1]["see"] += " Saffron too."                  # one shot changed: one picture, one move
    run(again, tmp_path)
    assert len(svc.pictures) == 5 and len(svc.moves) == 5 and svc.pictures[-1]["like"] == "pic1"
    again["redo"] = ["guest"]
    run(again, tmp_path)
    assert len(svc.pictures) == 6 and len(svc.moves) == 6
    assert len({p["key"] for p in svc.pictures}) == 6


def test_a_shot_that_would_not_be_made_stops_the_film_and_keeps_the_rest(svc, tmp_path):
    svc.fail = {"Cardamom": "The picture was not made: the picture model would not make it."}
    out = run(BOARD, tmp_path)
    assert "not whole yet" in out and "- spice: The picture was not made" in out and not svc.built
    svc.fail = {}
    out = run(BOARD, tmp_path)
    assert out.startswith("Made the film") and len(svc.pictures) == 5 and len(svc.moves) == 4


def test_the_look_is_never_lost_to_a_restart(svc, tmp_path):
    run(BOARD, tmp_path)
    svc.lost = {"pic1"}
    again = json.loads(json.dumps(BOARD))
    again["shots"][2]["see"] += " A ring of light."
    assert run(again, tmp_path).startswith("Made the film")
    sent = svc.pictures[-1]["like_file"]
    assert sent[0].endswith(".jpg") and sent[1] == (tmp_path / "videos/film/dalla-pour.jpg").read_bytes()


def test_a_call_cut_short_goes_on_where_it_was(svc, tmp_path):
    svc.slow = {"pic3"}
    out = run(BOARD, tmp_path)
    assert out.startswith("Still making the film dalla") and not svc.built
    svc.slow = set()
    assert run(BOARD, tmp_path).startswith("Made the film") and len(svc.pictures) == 4


def test_a_restarted_door_is_sent_the_picture_from_the_workspace(svc, tmp_path):
    svc.gone = True
    assert run(BOARD, tmp_path).startswith("Made the film")
    sent = [m for m in svc.moves if m["file"]]
    assert len(sent) == 1 and sent[0]["file"][0] == ".jpg" and sent[0]["file"][1].startswith(b"\xff\xd8\xff")


def test_a_storyboard_that_needs_changes_says_all_of_them_and_makes_nothing(svc, tmp_path):
    bad = {**BOARD, "style": "nice", "type": "fancy", "end": {}, "shots": [{"see": "coffee", "word": "a very long sentence of words"}, {"see": SEE, "move": "spin"}]}
    out = run(bad, tmp_path)
    for part in ("style:", "type:", "end:", "shot s1: see", "shot s1: word", "shot s2: move"):
        assert part in out, part
    assert not svc.pictures and "nothing was made" in out
    assert "shots: 2 to 8" in run({**BOARD, "shots": [{"see": SEE}]}, tmp_path)
    assert "no shot has a word" in run({**BOARD, "shots": [{"see": SEE}, {"see": SEE}]}, tmp_path)
    # a list sent as text is read
    assert run({**BOARD, "shots": json.dumps(BOARD["shots"])}, tmp_path).startswith("Made the film")


def test_the_skills_example_is_not_a_storyboard(svc, tmp_path):
    md = (Path(film.__file__).parent / "skills" / "film-direction.md").read_text(encoding="utf-8")
    assert film.EXAMPLE_STYLE in md and all(w in md for w in film.EXAMPLE_WORDS)
    mine = json.loads(json.dumps(BOARD))
    mine["style"] = film.EXAMPLE_STYLE.replace("Jeddah", "Riyadh")
    assert "the skill's example" in run(mine, tmp_path)
    mine = json.loads(json.dumps(BOARD))
    mine["shots"][0].update(word="خيط *واحد*", line="من أول ورقة")
    assert "the skill's example" in run(mine, tmp_path) and not svc.pictures
    assert run(BOARD, tmp_path).startswith("Made the film")


def test_the_person_is_asked_first_and_only_their_own_words_agree(svc, tmp_path):
    heard = ["سوّ لي ريل لمقهى دلّة، فيلم قصير بصور حلوة"]          # a film, with pictures: not a word about AI
    out = run(BOARD, tmp_path, heard)
    assert "END YOUR TURN" in out and film.QUESTION in out and not svc.pictures
    assert "Waiting for the person" in run({**BOARD, "agreed": "yes, AI pictures please"}, tmp_path, heard) and not svc.pictures
    assert "did not agree" in run(BOARD, tmp_path, heard + ["لا، أبغى لقطات حقيقية"]) and not svc.pictures
    out = run(BOARD, tmp_path, heard + ["لا، أبغى لقطات حقيقية"])
    assert "END YOUR TURN" in out
    assert run(BOARD, tmp_path, heard + ["لا، أبغى لقطات حقيقية", "تمام سوّه"]).startswith("Made the film")
    assert run(BOARD, tmp_path, heard + ["x"]).startswith("Made the film")                                # asked once a chat


def test_someone_who_asked_for_ai_pictures_is_not_asked_again_but_their_photo_always_is(svc, tmp_path):
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "pot.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 100)
    heard = ["اعمل لي فيديو بصور ذكاء اصطناعي للمقهى، وهذي صورة الدلة"]
    asked = {**BOARD, "product": "uploads/pot.jpg", "agreed": "بصور ذكاء اصطناعي"}
    out = run(asked, tmp_path, heard)
    assert "your photo (uploads/pot.jpg) is sent" in out and not svc.pictures
    assert run(asked, tmp_path, heard + ["موافق"]).startswith("Made the film")
    assert all(p["product"][1].startswith(b"\xff\xd8\xff") and p["product"][0].endswith(".jpg") for p in svc.pictures)
    # in another chat with no photo, what they wrote is enough; a quote they did not write is not
    assert "END YOUR TURN" in run({**BOARD, "agreed": "I want AI pictures"}, tmp_path, ["a reel for my cafe"], chat="c2")
    assert run({**BOARD, "name": "two", "agreed": "بصور ذكاء اصطناعي"}, tmp_path, heard, chat="c3").startswith("Made the film")


def test_the_offer_is_one_question_before_a_storyboard_is_written(svc, tmp_path):
    heard = ["سوّ لي ريل لمقهى دلّة"]
    offer = {"action": "film", "name": "dalla"}
    assert film.QUESTION in run(offer, tmp_path, heard) and "Waiting" in run(offer, tmp_path, heard)
    assert run(offer, tmp_path, heard + ["إيه"]).startswith("They agreed. Load the skill film-direction")
    assert not svc.pictures
    assert run(BOARD, tmp_path, heard + ["إيه"]).startswith("Made the film")             # and is not asked a second time


def test_a_promo_is_offered_a_film_before_stock_or_skills(svc, tmp_path, monkeypatch):
    heard = ["سوّ لي ريل لمقهى دلّة: لقطات قهوة عربية"]
    fetched = []

    async def footage(ws, root, chat, inp):
        fetched.append(inp)
        return "clips"
    monkeypatch.setattr(vrun, "_footage", footage)
    stock, skills = {"action": "footage", "stock": ["coffee"]}, {"action": "skill", "skill": ["video-direction", "promo-reel"]}
    assert "offer a film first" in run(skills, tmp_path, heard) and "offer a film first" in run(stock, tmp_path, heard)     # side by side
    assert not fetched
    book = film._book(tmp_path, "c1")
    book["offer_first"] -= 60
    film._keep(tmp_path, "c1", book)
    assert run(stock, tmp_path, heard) == "clips"                                        # called again: another kind of video
    assert "offer a film first" not in run(skills, tmp_path, heard)
    # never in the way of someone's own clip, a no, an explainer, a film already offered, or where pictures are off
    assert run(stock, tmp_path, ["cut uploads/talk.mp4 and add stock"], chat="c2") == "clips"
    assert run(stock, tmp_path, ["a cafe reel, no AI pictures"], chat="c3") == "clips"
    assert "offer a film" not in run({"action": "skill", "skill": ["explainer-video"]}, tmp_path, heard, chat="c4")
    run({"action": "film", "name": "x"}, tmp_path, heard, chat="c5")
    assert run(stock, tmp_path, heard, chat="c5") == "clips"
    contract._cache["value"]["pictures"] = False
    assert run(stock, tmp_path, heard, chat="c6") == "clips"


@pytest.mark.parametrize("reply", ["تمام بس بدون ذكاء اصطناعي", "ok but no AI please", "سوّه بطريقة ثانية", "yes, but don't send my photo",
                                   "أفضّل لقطات حقيقية", "لا", "ما أبي", "what does that cost?", "اوكي بس من غير صور"])
def test_a_yes_with_a_no_in_it_is_not_a_yes(svc, tmp_path, reply):
    heard = ["a reel for my cafe"]
    run({"action": "film", "name": "dalla"}, tmp_path, heard)
    out = run(BOARD, tmp_path, heard + [reply])
    assert not svc.pictures and not out.startswith(("Made", "They agreed")), out


@pytest.mark.parametrize("reply", ["yes", "Yes, go ahead", "ok", "sure!", "إيه", "ايه تمام", "أيوه", "اكيد", "موافق", "تمام سوّه", "يلا ابدأ", "نعم"])
def test_a_yes_as_people_write_it(svc, tmp_path, reply):
    heard = ["a reel for my cafe"]
    run({"action": "film", "name": "dalla"}, tmp_path, heard)
    assert run(BOARD, tmp_path, heard + [reply]).startswith("Made the film")


def test_no_ai_is_no_agreement_and_takes_an_earlier_one_back(svc, tmp_path):
    heard = ["a reel for my cafe, without AI pictures"]
    assert "does not want AI" in run({**BOARD, "agreed": "AI pictures"}, tmp_path, heard)
    first = ["اعمل لي فيديو بصور ذكاء اصطناعي"]
    assert run({**BOARD, "agreed": "بصور ذكاء اصطناعي"}, tmp_path, first, chat="c2").startswith("Made the film")
    n = len(svc.pictures)
    assert "does not want AI" in run({**BOARD, "redo": ["pour"]}, tmp_path, first + ["لا تستخدم الذكاء الاصطناعي"], chat="c2")
    assert len(svc.pictures) == n


def test_outside_a_chat_nothing_is_taken_as_agreement(svc, tmp_path):
    (tmp_path / "p.jpg").write_bytes(b"\xff\xd8\xff00")
    assert run({**BOARD, "agreed": ""}, tmp_path).startswith("Error: outside a chat")
    assert run({**BOARD, "agreed": "yes", "product": "p.jpg"}, tmp_path).startswith("Error: outside a chat")
    assert not svc.pictures


def test_a_photo_must_be_one_and_small_enough(svc, tmp_path):
    assert "is not a PNG" in run({**BOARD, "product": "uploads/none.jpg"}, tmp_path)
    (tmp_path / "big.png").write_bytes(b"\x89PNG" + b"0" * (8 * 1024 * 1024))
    assert "over 8 MB" in run({**BOARD, "product": "big.png"}, tmp_path)
    assert run({**BOARD, "product": "../../etc/passwd.png"}, tmp_path).startswith("Error")
    assert not svc.pictures


def test_the_days_allowance_is_said_and_the_film_is_kept_for_later(svc, tmp_path, monkeypatch):
    async def none(*a, **kw):
        raise video.OverAllowance("This organisation has used today's allowance for designed pictures.")
    monkeypatch.setattr(video, "make_picture", none)
    out = run(BOARD, tmp_path)
    assert "used today's allowance" in out and "another way" in out and not svc.built


def test_where_designed_pictures_are_off_nothing_is_offered(svc, tmp_path, monkeypatch):
    contract._cache["value"]["pictures"] = False
    assert "not on in this service" in run(BOARD, tmp_path)
    contract._cache["value"]["pictures"] = True
    whole = video_tool(True, "C")
    assert "film {name, style, shots" in whole["description"] and "film" in whole["input_schema"]["properties"]["action"]["enum"]
    assert "AI-made" not in VIDEO_PROMPT            # every agent carries that line: only the guide, which knows, offers a film
    ws = types.SimpleNamespace(root=tmp_path, subject="org1:user1", ws=None)

    async def warm(*a):
        return {}
    monkeypatch.setattr(video, "warm", warm)
    assert "Designed pictures are ON" in asyncio.run(vrun._guide(ws, tmp_path, True))
    contract._cache["value"]["pictures"] = False
    assert "Designed pictures" not in asyncio.run(vrun._guide(ws, tmp_path, True))


def test_music_is_matched_by_mood_and_can_be_none(svc):
    assert film._track("upbeat", 15)["id"] == "loud-track" and film._track("loud-track", 15)["id"] == "loud-track"
    assert film._track("none", 15) is None and film._track("", 15)["id"] == "calm-track"


def test_another_chats_film_is_never_written_over(svc, tmp_path):
    run(BOARD, tmp_path, chat="c1")
    out = run(BOARD, tmp_path, chat="c2")
    assert "videos/dalla-2.video.html" in out and (tmp_path / "videos/film/dalla-2-pour.jpg").is_file()
    assert files.mine(tmp_path, "c2", "dalla-2")
