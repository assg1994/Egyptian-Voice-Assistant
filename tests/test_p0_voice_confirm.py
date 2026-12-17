import sys; sys.path.insert(0, ".")
from voice_assistant.core import Action, Plan
from voice_assistant.wake_service import Segment, WakeService

class FakeTranscriber:
    def __init__(self, texts): self.texts = list(texts)
    def transcribe(self, audio): return self.texts.pop(0) if self.texts else ""

class BoomDialog:
    def __init__(self): raise AssertionError("dialog opened in default voice path!")

class FakeGlow:
    def __init__(self): self.states = []
    def show(self, state="listening"): self.states.append(state)
    def set_state(self, state): self.states.append(state)
    def hide(self): self.states.append("off")

def make_service(texts, spoken):
    svc = WakeService(cfg={"confirm_dialog_fallback": True},
                      transcriber=FakeTranscriber(texts),
                      glow=FakeGlow(), dialog_factory=BoomDialog,
                      speaker=lambda t: spoken.append(t) or True,
                      dry_run=False, confirm_timeout_s=2.0)
    return svc

def seg_queue(n=5):
    items = [Segment(audio=None, started_at=0, ended_at=1) for _ in range(n)]
    return lambda timeout: items.pop(0) if items else None

PLAN = Plan("دور على سعر الدولار",
            [Action("search", "https://www.google.com/search?q=x",
                    "سعر الدولار", "yellow")])

def test_voice_yes_no_dialog():
    spoken = []
    svc = make_service(["تمام"], spoken)
    assert svc._confirm(PLAN, seg_queue()) is True
    assert spoken and "تمام؟" in spoken[0] and "هبحث" in spoken[0], spoken
    assert "confirming" in svc.glow.states and "listening" in svc.glow.states
    print("voice yes, no dialog OK")

def test_voice_no_cancels():
    spoken = []
    svc = make_service(["لأ"], spoken)
    assert svc._confirm(PLAN, seg_queue()) is False
    assert any("لغيت" in t for t in spoken), spoken
    print("voice no OK")

def test_unclear_then_yes():
    spoken = []
    svc = make_service(["ايه ده", "ايوه"], spoken)
    assert svc._confirm(PLAN, seg_queue()) is True
    assert any("مش فاهم" in t for t in spoken), spoken
    print("unclear then yes OK")

def test_timeout_cancels_no_dialog_on_linux():
    spoken = []
    svc = make_service([], spoken)
    svc.cfg["confirm_dialog_fallback"] = False
    svc.confirm_timeout_s = 0.3
    assert svc._confirm(PLAN, lambda timeout: None) is False
    print("timeout cancel OK")


def test_confirm_semantics():
    from voice_assistant.wake_service import parse_confirm
    allow = ["تمام", "موافق", "يلا بينا", "يلا", "اوك", "أوك", "اوكي",
             "معاك", "أيوه", "ماشي", "اعملها", "نفذ", "دوس", "كمل",
             "صح", "حاضر", "اتفضل", "go", "okay", "yes", "ok", "يالا"]
    deny = ["لا", "وقف", "متعملش كدا", "لأ", "استنى", "إلغي", "بلاش",
            "سيبك", "مش دلوقتي", "رجع", "قف", "stop", "cancel", "no"]
    mixed = ["لا يلا", "تمام بس متعملش كدا", "مش موافق", "يلا لا",
             "اوك بس استنى"]
    for t in allow:
        assert parse_confirm(t) is True, t
    for t in deny + mixed:
        assert parse_confirm(t) is False, t
    for t in ["", "ايه ده", "مش عارف", "يمكن"]:
        # «مش عارف» contains negation مش -> False is also safe; only
        # truly ambiguous returns None.
        assert parse_confirm(t) in (None, False), t
    assert parse_confirm("يمكن") is None
    print("confirm semantics OK")


if __name__ == "__main__":
    test_voice_yes_no_dialog(); test_voice_no_cancels()
    test_unclear_then_yes(); test_timeout_cancels_no_dialog_on_linux(); test_confirm_semantics()
    print("ALL VOICE-CONFIRM TESTS PASS")
