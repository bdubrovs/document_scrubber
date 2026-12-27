"""
WHAT IS UNDER TEST
    scrubber/confirm.py: which choices of the page are accepted, adding
    approved accounts to the dictionary, and finding earlier copies that
    were not replaced.

HOW IT WORKS
    read_choice() gets hand-made lists of suspects, since it only looks at
    their fields. The dictionary tests work on real .xlsx files in tmp_path.
    The whole request is tested in test_ui.py. Every number is made up.
"""

from __future__ import annotations

import re

import pytest

from scrubber.confirm import MAX_PICKS, Added, add_accounts, old_copies, read_choice
from scrubber.dictionary import AccountDictionary, DictionaryError
from scrubber.manage import NotAccepted
from scrubber.suspects import Suspect
from tests.conftest import SAMPLE_ROWS, read_dictionary, write_dictionary

# Positions 0 to 5, as a run would list them.
ACCOUNT, BOTH, SSN, NEITHER, SHORT, SSN_WITH_ZERO = range(6)
SUSPECTS = [
    Suspect("44556677", "44556677", "label", suggested_id="ACCT4"),
    Suspect("234567890", "234567890", "nine_digits", ssn="234567890"),
    Suspect("23456789001", "23456789001", "ssn_inside", ssn="234567890"),
    Suspect("AB7654321", "AB7654321", "unlabelled_letters"),
    Suspect("34567890", "34567890", "label", suggested_id="ACCT5"),
    Suspect("3456789001", "03456789001", "ssn_inside", ssn="034567890"),
]


# Scenario: a request with an account, an SSN and a denied number.
# Protects: positions become the right numbers, each in its own list, and
# repr shows none of them.
# A failure means another number than the clicked one is added or replaced.
def test_choice_gives_the_numbers():
    choice = read_choice(SUSPECTS, [SHORT, ACCOUNT], [BOTH], [NEITHER])
    assert choice.accounts == ["34567890", "44556677"]
    assert choice.ssns == {"234567890"} and choice.denied == {"AB7654321"}
    assert not re.search(r"\d", repr(choice)) and not re.search(r"\d", repr(Added([("44556677", "X")], None)))


# Scenario: a nine_digits suspect (can be account or SSN) is approved as an
# account with no SSN selection and no denial.
# Protects: nine_digits numbers can be added to the dictionary as accounts
# even without a suggested ID; the validator doesn't reject this.
# A failure means a plain 9-digit number cannot be added to the dictionary,
# or is mistakenly rejected as "can't be an account".
def test_choice_nine_digits_as_account():
    # BOTH is nine_digits: can_be_account=True (via nine_digits) and ssn="234567890".
    choice = read_choice(SUSPECTS, [BOTH], [], [])
    assert choice.accounts == ["234567890"]
    assert choice.ssns == frozenset() and choice.denied == frozenset()


# Scenario: requests the page would never send, or that contradict themselves.
# Protects: each is refused, with a message that holds no full number.
# A failure means a wrong number reaches the dictionary, or a number shown as
# "denied" is replaced anyway.
@pytest.mark.parametrize("accounts, ssns, denied, message", [
    ("0", [], [], "bad choice"),
    (None, [], [], "bad choice"),
    (["0"], [], [], "bad choice"),
    ([True], [], [], "bad choice"),
    ([0.0], [], [], "bad choice"),
    ([-1], [], [], "bad choice"),
    ([len(SUSPECTS)], [], [], "bad choice"),
    ([ACCOUNT, ACCOUNT], [], [], "bad choice"),
    ([BOTH], [BOTH], [], "bad choice"),
    ([ACCOUNT], [], [ACCOUNT], "bad choice"),
    ([SSN], [], [], "bad choice"),               # can't be an account
    ([], [ACCOUNT], [], "bad choice"),           # can't be an SSN
    ([NEITHER], [], [], "bad choice"),
    ([ACCOUNT], [], [-1], "bad choice"),
    ([], [], [], "approve at least one number"),
    ([], [], [ACCOUNT], "approve at least one number"),
    ([BOTH], [SSN], [], "the same digits are approved"),
    ([SHORT], [SSN_WITH_ZERO], [], "the same digits are approved"),
    ([], [BOTH], [SSN], "the number ending 001 that you denied"),
    ([], [SSN_WITH_ZERO], [SHORT], "the number ending 890 that you denied"),
])
def test_choice_rules(accounts, ssns, denied, message):
    with pytest.raises(ValueError, match=message) as refused:
        read_choice(SUSPECTS, accounts, ssns, denied)
    assert not re.search(r"\d{4}", str(refused.value))


# Scenario: as many positions as allowed, and one more.
# Protects: the limit is where it should be.
# A failure means a long list is refused, or a huge one keeps the page busy.
def test_choice_limit():
    many = [Suspect(str(n), str(n), "label", suggested_id="X") for n in range(MAX_PICKS + 1)]
    assert len(read_choice(many, list(range(MAX_PICKS)), [], []).accounts) == MAX_PICKS
    with pytest.raises(ValueError, match="bad choice"):
        read_choice(many, list(range(MAX_PICKS + 1)), [], [])


# Scenario: accounts with leading zeros and with letters are added.
# Protects: they are stored as text, exactly, with the next IDs.
# A failure means Excel shows another number than the document.
def test_accounts_saved_as_text(make_settings):
    settings = make_settings()
    added = add_accounts(["000077665544", "AB1234567"], settings)
    rows = [("000077665544", "ACCT4"), ("AB1234567", "ACCT5")]
    assert added.ids == rows
    assert read_dictionary(settings.dictionary) == SAMPLE_ROWS + rows


# Scenario: the page sends IDs typed for the accounts: none at all, one for
# each, and lists that don't fit the accounts.
# Protects: every ID stays with its own number, and a list that doesn't fit is
# refused; repr shows no ID.
# A failure means an account gets the ID meant for another one.
def test_choice_keeps_ids_with_their_numbers():
    assert read_choice(SUSPECTS, [SHORT, ACCOUNT], [], []).own_ids == ["", ""]
    choice = read_choice(SUSPECTS, [SHORT, ACCOUNT], [], [], ["LEE-1", ""])
    assert list(zip(choice.accounts, choice.own_ids)) == [("34567890", "LEE-1"), ("44556677", "")]
    assert "LEE" not in repr(choice)
    for ids in ("LEE-1", {}, [], ["LEE-1"], ["LEE-1", None], ["LEE-1", 5], ["A", "B", "C"]):
        with pytest.raises(ValueError, match="bad choice"):
            read_choice(SUSPECTS, [SHORT, ACCOUNT], [], [], ids)


# Scenario: three accounts are approved, the middle one with an ID of its own;
# then the request is repeated with another ID.
# Protects: the typed ID is saved, numbering goes on without a gap, and a
# repeat keeps the saved ID and leaves the file alone.
# A failure means typed IDs are ignored, or a second click changes an ID that
# is already in copies.
def test_own_ids_are_saved(make_settings):
    settings = make_settings()
    numbers = ["55443322", "66554433", "77665544"]
    rows = [("55443322", "ACCT4"), ("66554433", "LEE-1"), ("77665544", "ACCT5")]
    assert add_accounts(numbers, settings, ["", "LEE-1", ""]).ids == rows
    assert read_dictionary(settings.dictionary) == SAMPLE_ROWS + rows
    before = settings.dictionary.read_bytes()
    assert add_accounts(numbers, settings, ["", "KIM-2", ""]) == Added(rows, None)
    assert settings.dictionary.read_bytes() == before


# Scenario: two accounts are approved, and one ID can't be used: it is an ACCT
# ID, the same as the other one's, or contains the number of either account.
# Protects: neither account is added, no backup is made, and the message names
# the right number by its last 3 digits only.
# A failure means half of a request is saved, or an ID carries an account
# number into every copy.
@pytest.mark.parametrize("ids, ending, reason", [
    (["", "ACCT9"], "433", "given automatically"),
    (["LEE-1", "lee1"], "433", "already has the ID LEE-1"),
    (["C-55443322", ""], "322", "contains an account number"),
    (["", "C-55443322"], "433", "contains an account number"),
    (["C-66554433", ""], "322", "contains the number of another account"),
])
def test_one_bad_id_adds_nothing(make_settings, ids, ending, reason):
    settings = make_settings()
    before = settings.dictionary.read_bytes()
    with pytest.raises(NotAccepted, match=f"ending {ending}: .*{reason}.*Nothing was added") as refused:
        add_accounts(["55443322", "66554433"], settings, ids)
    assert not re.search(r"\d{4}", str(refused.value))
    assert settings.dictionary.read_bytes() == before
    assert not list(settings.dictionary.parent.glob("*.backup-*"))


# Scenario: the same account is approved twice.
# Protects: it keeps its ID, no row is added and the file isn't touched.
# A failure means clicking again after an error doubles rows.
def test_repeat_adds_nothing(make_settings):
    settings = make_settings()
    first = add_accounts(["55443322"], settings)
    before = settings.dictionary.read_bytes()
    assert add_accounts(["55443322"], settings) == Added(first.ids, None)
    assert settings.dictionary.read_bytes() == before


# Scenario: the dictionary in the settings is a link to a file elsewhere.
# Protects: the file it points to gets the row; the link stays a link.
# A failure means the owner's real dictionary silently stops being updated.
def test_link_stays_a_link(tmp_path, make_settings):
    (tmp_path / "shared").mkdir()
    real = write_dictionary(tmp_path / "shared" / "real.xlsx", SAMPLE_ROWS)
    link = tmp_path / "link.xlsx"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("links aren't allowed here")
    add_accounts(["99887766"], make_settings(dictionary=link))
    assert link.is_symlink() and ("99887766", "ACCT4") in read_dictionary(real)


# Scenario: backup_dictionary on, then off.
# Protects: the setting is followed; the backup holds the dictionary as it was.
# A failure means there is no way back after a wrong approval.
def test_backup_setting(make_settings):
    settings = make_settings(backup_dictionary=True)
    assert read_dictionary(add_accounts(["11223344"], settings).backup) == SAMPLE_ROWS
    assert add_accounts(["22334455"], make_settings(backup_dictionary=False)).backup is None


# Scenario: the operating system refuses the save (as Windows does while
# another program holds the file).
# Protects: the error names the file and says nothing was added, without its
# full path.
# A failure means "unexpected error" instead of something to act on.
def test_save_error_is_explained(make_settings, monkeypatch):
    def refuse(self, backup):
        """Stands in for save() on a file another program holds."""
        raise PermissionError(13, "Permission denied", str(self.path))

    monkeypatch.setattr(AccountDictionary, "save", refuse)
    with pytest.raises(DictionaryError) as refused:
        add_accounts(["55443322"], make_settings())
    assert str(refused.value) == ("couldn't save accounts.xlsx (Permission denied); "
                                  "nothing was added to it")


# Scenario: copies of two runs: one replaced, one renamed, one deleted since,
# and files without a copy in either run.
# Protects: only the copy that still exists and wasn't replaced is named.
# A failure means a copy that still shows an approved number goes unnoticed,
# or the page asks to delete the new copy.
def test_old_copies(tmp_path):
    same, renamed, new, deleted = (tmp_path / name for name in ("same", "old", "new", "deleted"))
    for path in (same, renamed, new):
        path.write_text("x")
    assert old_copies([same, renamed, deleted, None], [same, new, None, None]) == [renamed]
    # The second scrub failed for that file, so there is no new copy at all.
    assert old_copies([renamed], [None]) == [renamed]
