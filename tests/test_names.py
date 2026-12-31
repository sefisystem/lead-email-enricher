from src.names import (
    generate_candidates,
    localpart_matches_owner,
    make_provided_candidate,
    normalize_token,
    parse_person_name,
)


def localparts(candidates):
    return [c["localpart"] for c in candidates]


def test_exact_eight_patterns_for_john_doe():
    candidates = generate_candidates("John", "Doe", "example.com")
    orders = [c["order"] for c in candidates]
    assert orders == [1, 2, 3, 4, 5, 6, 7, 8], f"Orders: {orders}"
    assert localparts(candidates) == [
        "john",
        "jdoe",
        "john.doe",
        "johndoe",
        "doe",
        "j.doe",
        "john.d",
        "jd",
    ]
    removed = {
        "lastnamefirst",
        "first_last",
        "last.first",
        "first-last",
        "f",
        "first1",
        "first123",
    }
    assert all(c["key"] not in removed for c in candidates)
    # Verify all emails end with @example.com
    assert all(c["email"].endswith("@example.com") for c in candidates)


def test_nickname_is_probed_before_formal_for_each_pattern():
    candidates = generate_candidates("Michael", "Doe", "example.com")
    assert candidates[0]["key"] == "first"
    assert candidates[1]["key"] == "first"
    assert candidates[0]["order"] == 1
    assert candidates[1]["order"] == 1
    assert [c["localpart"] for c in candidates[:2]] == ["mike", "michael"]
    assert {c["order"] for c in candidates} == {1, 2, 3, 4, 5, 6, 7, 8}
    removed = {
        "lastnamefirst",
        "first_last",
        "last.first",
        "first-last",
        "f",
        "first1",
        "first123",
    }
    assert all(c["key"] not in removed for c in candidates)


def test_bob_and_chris_are_prioritized():
    robert = generate_candidates("Robert", "Smith", "example.com")
    assert localparts(robert)[:8] == [
        "bob",
        "robert",
        "bsmith",
        "rsmith",
        "bob.smith",
        "robert.smith",
        "bobsmith",
        "robertsmith",
    ]
    chris = generate_candidates("Christopher", "Smith", "example.com")
    assert localparts(chris)[:6] == [
        "chris",
        "christopher",
        "csmith",
        "chris.smith",
        "christopher.smith",
        "chrissmith",
    ]
    # A lead already named Mike still tries the nickname before the formal name.
    mike = generate_candidates("Mike", "Doe", "example.com")
    assert localparts(mike)[:2] == ["mike", "michael"]


def test_single_name_only_generates_first_pattern():
    # All remaining patterns after `first` require {last}.
    locals_set = set(localparts(generate_candidates("Cher", "", "example.com")))
    assert locals_set == {"cher"}


def test_names_are_lowercased_and_ascii_normalized():
    candidates = generate_candidates("José", "Müller", "example.com")
    locals_set = set(localparts(candidates))
    assert "jose" in locals_set
    assert "jmuller" in locals_set
    assert "jose.muller" in locals_set
    assert "josemuller" in locals_set


def test_hyphen_and_apostrophe_are_removed():
    assert normalize_token("Mary-Jane") == "maryjane"
    assert normalize_token("O'Connor") == "oconnor"
    assert normalize_token("  D'Angelo-Smith ") == "dangelosmith"


def test_parse_title_and_suffix():
    assert parse_person_name("Dr. John Doe Jr.") == ("john", "doe")
    assert parse_person_name("Prof. Jane Q. Public PhD") == ("jane", "public")


def test_parse_last_comma_first():
    assert parse_person_name("Doe, John") == ("john", "doe")
    assert parse_person_name("van der Berg, Mary-Jane") == ("maryjane", "berg")


def test_multi_part_surname_uses_final_token():
    assert parse_person_name("John van der Berg") == ("john", "berg")


def test_surname_ma_is_not_stripped_as_a_degree_suffix():
    assert parse_person_name("John Ma") == ("john", "ma")
    assert parse_person_name("John Doe Ma") == ("john", "doe")


def test_trailing_initial_is_not_treated_as_a_surname():
    assert parse_person_name("Nicole G.") == ("nicole", "")
    assert parse_person_name("Jose S.") == ("jose", "")
    assert parse_person_name("Jose M. Gomez") == ("jose", "gomez")
    locals_set = set(localparts(generate_candidates("Nicole", "", "example.com")))
    assert locals_set == {"nikki", "nicole"}


def test_empty_name():
    assert parse_person_name("") == ("", "")
    assert generate_candidates("", "Doe", "example.com") == []


def test_owner_localpart_matches_all_patterns():
    # The eight probed patterns plus legacy supplied-address forms that are
    # recognised (but never guessed) even though they produced zero guesses.
    for local in (
        "john",
        "johndoe",
        "jdoe",
        "john.doe",
        "doe",
        "j.doe",
        "john.d",
        "jd",
        "doejohn",
        "djohn",
        "doe.john",
        "John_Doe",
        "john-doe",
        "j",
        "john1",
        "john123",
        "jdoe77",
    ):
        assert localpart_matches_owner(local, "john", "doe"), local


def test_first_plus_last_initial_is_rejected_except_dotted_first_l():
    assert not localpart_matches_owner("johnd", "john", "doe")
    assert not localpart_matches_owner("JohnD", "john", "doe")
    assert not localpart_matches_owner("johnd77", "john", "doe")
    assert localpart_matches_owner("john.d", "john", "doe")
    assert not localpart_matches_owner("andriis", "andrii", "spivak")
    assert localpart_matches_owner("andrii.s", "andrii", "spivak")


def test_role_and_other_names_do_not_match_owner():
    for local in (
        "info",
        "hello",
        "sales",
        "office",
        "contact",
        "reception",
        "john.info",
        "jane.doe",
        "cleaning",
    ):
        assert not localpart_matches_owner(local, "john", "doe"), local


def test_single_name_owner_match():
    assert localpart_matches_owner("anthony", "anthony", "")
    assert localpart_matches_owner("Anthony2", "anthony", "")
    assert not localpart_matches_owner("info", "anthony", "")


def test_owner_address_extra_name_forms():
    # Real-world owner mailboxes seen in the master list.
    assert localpart_matches_owner("pierresr", "pierre", "chevrier")
    assert localpart_matches_owner("lanas", "lana", "")
    assert not localpart_matches_owner("adamc", "adam", "clark")
    assert localpart_matches_owner("adam.c", "adam", "clark")
    assert localpart_matches_owner("danko", "max", "danko")
    assert localpart_matches_owner("clarka", "adam", "clark")
    assert localpart_matches_owner("pierresr77", "pierre", "chevrier")
    assert localpart_matches_owner("steve", "stephen", "ellis")
    assert localpart_matches_owner("bob", "robert", "")
    assert localpart_matches_owner("mike.smith", "michael", "smith")


def test_different_persons_name_does_not_match_owner():
    # Same surname or first name as someone else is still not the owner.
    assert not localpart_matches_owner("tbenoit", "grant", "benoit")
    assert not localpart_matches_owner("bbrown", "david", "brown")
    assert not localpart_matches_owner("adam", "zach", "steenbergen")


def test_provided_candidate_is_lowercased():
    candidate = make_provided_candidate("Andrew@HarbourViewElectrical.com")
    assert candidate["email"] == "andrew@harbourviewelectrical.com"
    assert candidate["key"] == "provided"
    assert candidate["order"] == 1
    assert make_provided_candidate("mailto:Info@Flye.AI")["email"] == "info@flye.ai"
    assert make_provided_candidate("<Info@Flye.AI>")["email"] == "info@flye.ai"


def test_duplicate_patterns_are_removed():
    # A one-letter first name and last name can collide across patterns.
    candidates = generate_candidates("J", "D", "example.com")
    values = localparts(candidates)
    assert len(values) == len(set(values))
