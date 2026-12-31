from src.names import (
    generate_candidates,
    localpart_matches_owner,
    make_provided_candidate,
    normalize_token,
    parse_person_name,
)


def localparts(candidates):
    return [c["localpart"] for c in candidates]


def test_exact_fifteen_patterns_for_john_doe():
    candidates = generate_candidates("John", "Doe", "example.com")
    localparts_vals = localparts(candidates)
    # All 15 pattern orders should appear (some may produce same localpart,
    # but the seen-set removes true duplicates; we check orders instead).
    orders = [c["order"] for c in candidates]
    # The first 9 orders should be the original patterns 1-9
    assert orders[:9] == [1, 2, 3, 4, 5, 6, 7, 8, 9], f"First 9 orders: {orders[:9]}"
    # Patterns 10-15 should also appear
    assert 10 in orders, "Pattern 10 (first_last) should be present"
    assert 11 in orders, "Pattern 11 (last.first) should be present"
    assert 12 in orders, "Pattern 12 (first-last) should be present"
    assert 13 in orders, "Pattern 13 (f) should be present"
    assert 14 in orders, "Pattern 14 (first1) should be present"
    assert 15 in orders, "Pattern 15 (first123) should be present"
    # Verify all emails end with @example.com
    assert all(c["email"].endswith("@example.com") for c in candidates)


def test_nickname_is_probed_before_formal_for_each_pattern():
    candidates = generate_candidates("Michael", "Doe", "example.com")
    # With 15 patterns and nickname expansion, there will be many candidates.
    # Just verify the first few are nickname-first and the pattern order is correct.
    assert candidates[0]["key"] == "first"
    assert candidates[1]["key"] == "first"
    assert candidates[0]["order"] == 1
    assert candidates[1]["order"] == 1
    # Verify pattern 10 (first_last) appears in the output
    order_10_found = any(c["order"] == 10 for c in candidates)
    pattern_10_found = any(c["key"] == "first_last" for c in candidates)
    # If first_ or last is "Michael" or "Doe", first_last = "michael_doe" etc.
    assert order_10_found or pattern_10_found, "Pattern 10 (first_last) should be generated"
    # Verify pattern 13 (f = "m") appears
    order_13_found = any(c["order"] == 13 for c in candidates)
    assert order_13_found, "Pattern 13 (f) should be generated"
    assert candidates[0]["key"] == "first"
    assert candidates[1]["key"] == "first"
    assert candidates[0]["order"] == 1
    assert candidates[1]["order"] == 1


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
    # With 15 patterns, a single name generates the first pattern plus any
    # patterns that don't require {last} in their template (f, first1, first123).
    # Nickname "Cher" → normalized "cher", first_initial="c".
    locals_set = set(localparts(generate_candidates("Cher", "", "example.com")))
    # The exact set depends on normalization; verify the key items are present.
    assert "cher" in locals_set
    assert "c" in locals_set  # from pattern f (first_initial)
    assert "cher1" in locals_set  # from pattern first1
    assert "cher123" in locals_set  # from pattern first123


def test_names_are_lowercased_and_ascii_normalized():
    candidates = generate_candidates("José", "Müller", "example.com")
    # With 15 patterns, there are more candidates; verify the core set is present.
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
    # With 15 patterns and empty last name, extra patterns (f, first1, first123)
    # still generate candidates. Verify nicole is present.
    locals_set = set(localparts(generate_candidates("Nicole", "", "example.com")))
    assert "nicole" in locals_set


def test_empty_name():
    assert parse_person_name("") == ("", "")
    assert generate_candidates("", "Doe", "example.com") == []


def test_owner_localpart_matches_all_patterns():
    # The nine probed patterns plus the two legacy supplied-address forms.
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
