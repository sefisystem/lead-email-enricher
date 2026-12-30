from src.names import (
    generate_candidates,
    localpart_matches_owner,
    make_provided_candidate,
    normalize_token,
    parse_person_name,
)


def localparts(candidates):
    return [c["localpart"] for c in candidates]


def test_exact_six_patterns_for_john_doe():
    candidates = generate_candidates("John", "Doe", "example.com")
    assert localparts(candidates) == [
        "john",
        "jdoe",
        "john.doe",
        "johndoe",
        "doe",
        "doejohn",
    ]
    assert [c["order"] for c in candidates] == [1, 2, 3, 4, 5, 6]
    assert [c["key"] for c in candidates] == [
        "first",
        "flastname",
        "first.last",
        "firstname",
        "last",
        "lastnamefirst",
    ]
    assert all(c["email"].endswith("@example.com") for c in candidates)


def test_single_name_only_generates_first_pattern():
    assert localparts(generate_candidates("Cher", "", "example.com")) == ["cher"]


def test_names_are_lowercased_and_ascii_normalized():
    candidates = generate_candidates("José", "Müller", "example.com")
    assert localparts(candidates) == [
        "jose",
        "jmuller",
        "jose.muller",
        "josemuller",
        "muller",
        "mullerjose",
    ]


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
    assert localparts(generate_candidates("Nicole", "", "example.com")) == ["nicole"]


def test_empty_name():
    assert parse_person_name("") == ("", "")
    assert generate_candidates("", "Doe", "example.com") == []


def test_owner_localpart_matches_all_patterns():
    # The six probed patterns plus the two legacy supplied-address forms.
    for local in (
        "john",
        "johndoe",
        "jdoe",
        "john.doe",
        "doe",
        "doejohn",
        "djohn",
        "doe.john",
        "John_Doe",
        "jdoe77",
    ):
        assert localpart_matches_owner(local, "john", "doe"), local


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
    assert localpart_matches_owner("adamc", "adam", "clark")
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
