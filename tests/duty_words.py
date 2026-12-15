"""What a template's duty.py tells its owner, from its own `WORDS` table (SOP Duty rule 12).

`run_duty` runs a duty.py with its `tell` and `tell_done` watched, so a template test reads which
note went out with which values, and the stand-in bevo keeps the words the owner got.
`LanguageChecks` is what every template's words pass, in every language.
"""
import ast
import json
import re

#: Where a duty's run starts: everything above it only defines.
RUN_STARTS = "\n# Set up at once"
PUSH_MAX = 80


def words_of(duty):
    """duty.py's WORDS, read without running it."""
    for node in ast.parse(duty.read_text()).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "WORDS":
            return ast.literal_eval(node.value)
    raise AssertionError("%s has no WORDS" % duty)


def run_duty(duty, fake):
    """Run duty.py, with `fake` already installed as `bevo`. Each note is recorded as (name, values)
    on `fake.notes` (or `fake.quiet`, when the fake keeps quiet ones apart) and `fake.dones`."""
    source = duty.read_text()
    head, mark, tail = source.partition(RUN_STARTS)
    assert mark, "duty.py starts its run under a %r comment" % RUN_STARTS.strip()
    scope = {"__name__": "__main__"}
    exec(compile(head, str(duty), "exec"), scope)
    tell, tell_done = scope["tell"], scope["tell_done"]

    def watched_tell(name, quiet=False, **values):
        quiet_ones = getattr(fake, "quiet", None)
        (quiet_ones if quiet and quiet_ones is not None else fake.notes).append((name, values))
        return tell(name, quiet=quiet, **values)

    def watched_done(name, **values):
        fake.dones.append((name, values))
        tell_done(name, **values)

    scope.update(tell=watched_tell, tell_done=watched_done)
    # Padded so a traceback names duty.py's own line numbers.
    exec(compile("\n" * head.count("\n") + mark + tail, str(duty), "exec"), scope)


class Said:
    """The stand-in bevo's side of a note: the words the owner got, and the owner's app language."""

    def init_said(self, locale=None):
        self.texts, self.pushes, self.summaries, self.locale = [], [], [], locale

    def notify(self, text, quiet=False, push=None, **values):
        assert not values, "a note is worded in duty.py, never by Butler: %r" % (values,)
        self.texts.append(text)
        self.pushes.append(None if quiet else push)

    def done(self, summary=None, **values):
        assert not values, "a note is worded in duty.py, never by Butler: %r" % (values,)
        self.summaries.append(summary)
        raise self.Done(0)

    def read(self, path, params=None):
        assert path == "/me", path
        return {"user": {"locale": self.locale}}


class LanguageChecks:
    """Mixed into a template's tests: DUTY and RECIPE_PATH are set there, and LONG gives the
    longest real value of any placeholder a push carries."""

    DUTY = None
    RECIPE_PATH = None
    LONG = {}

    def words(self):
        return words_of(self.DUTY)

    def test_every_language_words_every_note_with_the_same_values(self):
        words = self.words()
        english = words["en"]
        self.assertEqual(sorted(words), ["en", "ko", "zh"])
        names = lambda text: set(re.findall(r"\{(\w+)\}", text or ""))
        for lang, notes in words.items():
            self.assertEqual(set(notes), set(english), lang)
            for name, note in notes.items():
                self.assertLessEqual(set(note), {"text", "push"}, (lang, name))
                for field in ("text", "push"):
                    self.assertEqual(names(note.get(field)), names(english[name].get(field)), (lang, name, field))

    def test_a_push_fits_the_lock_screen_with_the_longest_values(self):
        for lang, notes in self.words().items():
            for name, note in notes.items():
                if note.get("push"):
                    push = re.sub(r"\{(\w+)\}", lambda m: str(self.LONG.get(m.group(1), "-$123,456.78")), note["push"])
                    self.assertLessEqual(len(push), PUSH_MAX, (lang, name, push))

    def test_every_note_is_sent_and_only_through_the_table(self):
        source = self.DUTY.read_text()
        sent = set(re.findall(r'\btell(?:_done)?\("([a-z_]+)"', source))
        self.assertEqual(sent, set(self.words()["en"]))
        self.assertEqual(re.findall(r"bevo\.(?:notify|done)\(", source), ["bevo.notify(", "bevo.done("])

    def test_a_finished_note_has_no_push_of_its_own(self):
        finished = set(re.findall(r'\btell_done\("([a-z_]+)"', self.DUTY.read_text()))
        for lang, notes in self.words().items():
            for name in finished:
                self.assertNotIn("push", notes[name], (lang, name))

    def test_the_recipe_carries_no_wording_and_takes_the_language(self):
        recipe = json.loads(self.RECIPE_PATH.read_text())
        self.assertNotIn("notes", recipe)
        self.assertEqual(recipe["params"]["properties"]["LANGUAGE"]["enum"], ["en", "ko", "zh"])
        self.assertNotIn("LANGUAGE", recipe["params"].get("required", []))
