import csv

import pytest

from src.leads import LeadFileError, load_leads


def write_csv(path, headers, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)


def test_prefers_company_email_domain(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["Owner Name", "Company Email", "Company Website", "Company"],
        [["John Morad", "info@flye.ai", "https://ignore-this.com", "Flye"]],
    )
    leads = load_leads(str(path))
    assert len(leads) == 1
    lead = leads[0]
    assert lead.first_name == "john"
    assert lead.last_name == "morad"
    assert lead.domain == "flye.ai"
    assert lead.domain_source == "company_email"
    assert lead.candidates[0]["email"] == "john@flye.ai"


def test_falls_back_to_website(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["name", "website"],
        [["Jane O'Connor", "https://www.acme.co.uk/about"]],
    )
    lead = load_leads(str(path))[0]
    assert lead.domain == "acme.co.uk"
    assert lead.domain_source == "website"
    assert lead.candidates[0]["email"] == "jane@acme.co.uk"
    assert "jane.oconnor@acme.co.uk" in [c["email"] for c in lead.candidates]


def test_first_name_column_fills_missing_surname(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "first_name", "last_name", "email"],
        [["John", "John", "Smith", "info@acme.com"]],
    )
    lead = load_leads(str(path))[0]
    assert (lead.first_name, lead.last_name) == ("john", "smith")
    assert "johnsmith@acme.com" in [c["email"] for c in lead.candidates]


def test_owner_name_wins_over_multi_word_last_name_column(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "first_name", "last_name", "email"],
        [["Brendan Michael Fee", "Brendan", "Michael Fee", "info@whiskeyjackcleaning.ca"]],
    )
    lead = load_leads(str(path))[0]
    assert (lead.first_name, lead.last_name) == ("brendan", "fee")
    localparts = [c["localpart"] for c in lead.candidates]
    assert localparts[:5] == [
        "brendan",
        "bfee",
        "brendan.fee",
        "brendanfee",
        "fee",
    ]
    assert "brendanf" not in localparts
    assert "brendanmichaelfee" not in localparts


def test_bell_net_and_jet2_are_free_providers(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email"],
        [["Zakaria Khalil", "theplumbingguy@bell.net"], ["Glen Cook", "Glenmove@jet2.net"]],
    )
    leads = load_leads(str(path))
    assert [lead.email_handling for lead in leads] == [
        "provided_free_provider",
        "provided_free_provider",
    ]
    assert [lead.candidates[0]["email"] for lead in leads] == [
        "theplumbingguy@bell.net",
        "glenmove@jet2.net",
    ]


def test_first_and_last_name_columns(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["First Name", "Last Name", "Email"],
        [["Samuel", "Lee", "s.lee@contoso.com"]],
    )
    lead = load_leads(str(path))[0]
    assert (lead.first_name, lead.last_name) == ("samuel", "lee")
    assert lead.domain == "contoso.com"


def test_missing_domain_marks_lead_invalid(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(path, ["owner_name", "company_email"], [["Robert", ""]])
    lead = load_leads(str(path))[0]
    assert lead.error == "no_usable_domain"
    assert lead.is_actionable is False


def test_missing_name_marks_lead_invalid(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(path, ["owner_name", "website"], [["", "https://acme.com"]])
    lead = load_leads(str(path))[0]
    assert lead.error == "missing_or_unparseable_owner_name"


def test_duplicate_ids_are_made_unique(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["id", "owner_name", "website"],
        [["abc", "John Doe", "https://a.com"], ["abc", "Jane Roe", "https://b.com"]],
    )
    leads = load_leads(str(path))
    assert [lead.lead_id for lead in leads] == ["abc", "abc#2"]


def test_csv_without_required_columns_errors(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(path, ["foo", "bar"], [["x", "y"]])
    with pytest.raises(LeadFileError):
        load_leads(str(path))


def test_free_provider_email_is_verified_as_is_without_guessing(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email", "website"],
        [["Candice Crantz", "elysiancleanltd@gmail.com", "https://elysiancleaning.ca"]],
    )
    lead = load_leads(str(path))[0]
    assert lead.email_handling == "provided_free_provider"
    assert [c["email"] for c in lead.candidates] == ["elysiancleanltd@gmail.com"]
    assert lead.domain == "gmail.com"


def test_us_isp_mail_is_a_free_provider(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email"],
        [["Jennifer Rolf", "homesweephome@sbcglobal.net"]],
    )
    lead = load_leads(str(path))[0]
    assert lead.email_handling == "provided_free_provider"
    assert lead.domain == "sbcglobal.net"
    assert [c["email"] for c in lead.candidates] == ["homesweephome@sbcglobal.net"]


def test_accept_all_providers_are_skipped_without_probing(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email"],
        [
            ["Andrea Maug", "maugcleaning@yahoo.com"],
            ["Someone Else", "person@yahoo.co.uk"],
            ["Chantelle Welsh", "rosiebloom@outlook.com"],
            ["Another Person", "contact@outlook.fr"],
            ["Rasul Gadirov", "duct.pros@aol.com"],
            ["Aubrey Thoede", "dirtfree@ymail.com"],
            ["Sifredo Flores", "smartcleaning@mail.com"],
        ],
    )
    leads = load_leads(str(path))
    for lead in leads:
        assert lead.email_handling == "skipped_free_provider"
        assert lead.error == "skipped_accept_all_provider"
        assert lead.candidates == []
        assert lead.is_actionable is False


def test_initial_only_last_name_does_not_generate_surname_patterns(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(path, ["owner_name", "email"], [["Nicole G.", "info@example.com"]])
    lead = load_leads(str(path))[0]
    assert (lead.first_name, lead.last_name) == ("nicole", "")
    assert lead.email_handling == "provided_discarded"
    # With the eight patterns, a single name only uses the first-name pattern.
    local_parts = [c["localpart"] for c in lead.candidates]
    assert local_parts == ["nikki", "nicole"]


def test_canadian_isp_mail_is_a_free_provider(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(path, ["owner_name", "email"], [["Kim Clark", "kimaid@bellnet.ca"]])
    lead = load_leads(str(path))[0]
    assert lead.domain_type == "webmail"
    assert lead.email_handling == "provided_free_provider"
    assert [c["email"] for c in lead.candidates] == ["kimaid@bellnet.ca"]


def test_owner_name_company_email_is_verified_as_is(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email", "website"],
        [["Maurice Jones", "maurice.jones@kerridge.ca", "https://kireicleaning.ca"]],
    )
    lead = load_leads(str(path))[0]
    assert lead.email_handling == "provided_owner_address"
    assert [c["email"] for c in lead.candidates] == ["maurice.jones@kerridge.ca"]
    assert lead.domain == "kerridge.ca"


def test_owner_email_with_initial_and_last_or_number_matches(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email"],
        [["Jane Doe", "jdoe77@acme.com"], ["John Doe", "Djohn@acme.com"]],
    )
    leads = load_leads(str(path))
    assert [lead.email_handling for lead in leads] == [
        "provided_owner_address",
        "provided_owner_address",
    ]
    assert [lead.candidates[0]["email"] for lead in leads] == [
        "jdoe77@acme.com",
        "djohn@acme.com",
    ]


def test_legacy_zero_hit_forms_are_still_recognized_when_supplied(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email"],
        [
            ["John Doe", "doejohn@acme.com"],
            ["John Doe", "john_doe@acme.com"],
            ["John Doe", "doe.john@acme.com"],
            ["John Doe", "john-doe@acme.com"],
            ["John Doe", "john1@acme.com"],
            ["John Doe", "john123@acme.com"],
        ],
    )
    leads = load_leads(str(path))
    assert [lead.email_handling for lead in leads] == [
        "provided_owner_address"
    ] * len(leads)
    # They are verified as supplied, not guessed.
    assert [lead.candidates[0]["key"] for lead in leads] == ["provided"] * len(leads)


def test_initial_not_matching_owner_first_name_is_discarded(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(path, ["owner_name", "email"], [["Grant Benoit", "tbenoit@vmh.ca"]])
    lead = load_leads(str(path))[0]
    assert lead.email_handling == "provided_discarded"
    assert lead.candidates[0]["email"] == "grant@vmh.ca"


def test_role_inbox_is_discarded_and_patterns_guessed(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email"],
        [["John Morad", "info@flye.ai"], ["Jane Roe", "sales@acme.co.uk"]],
    )
    leads = load_leads(str(path))
    for lead in leads:
        assert lead.email_handling == "provided_discarded"
        assert len(lead.candidates) == 8
        assert "info@flye.ai" not in [c["email"] for c in lead.candidates]
    assert leads[0].candidates[0]["email"] == "john@flye.ai"
    assert leads[1].candidates[0]["email"] == "jane@acme.co.uk"
    assert "discarded supplied address info@flye.ai" in leads[0].notes


def test_other_persons_name_on_company_domain_is_discarded(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(path, ["owner_name", "email"], [["John Smith", "linda@acme.com"]])
    lead = load_leads(str(path))[0]
    assert lead.email_handling == "provided_discarded"
    assert lead.candidates[0]["email"] == "john@acme.com"


def test_multi_owner_name_matches_either_owner(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email"],
        [["Ron Richards; Wandlyn Richards", "wandlyn@enviromasters.com"]],
    )
    lead = load_leads(str(path))[0]
    assert lead.email_handling == "provided_owner_address"
    assert [c["email"] for c in lead.candidates] == ["wandlyn@enviromasters.com"]


def test_owner_address_extra_forms_are_verified_as_is(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "email"],
        [
            ["Pierre Chevrier", "pierresr@ottawadrivewayexperts.com"],
            ["Lana", "lanas@thisiswhyweclean.com"],
            ["Adam Clark", "adamc@xmtconstruction.ca"],
            ["Adam Clark", "adam.c@xmtconstruction.ca"],
            ["Max Danko", "danko@puremaids.ca"],
            ["Stephen Ellis", "steve@stellis.ca"],
            ["Kal Kochar", "papa@papaplumbing.ca"],
        ],
    )
    leads = load_leads(str(path))
    assert [lead.email_handling for lead in leads] == [
        "provided_owner_address",
        "provided_owner_address",
        "provided_discarded",
        "provided_owner_address",
        "provided_owner_address",
        "provided_owner_address",
        "provided_discarded",
    ]
    # Concatenated first+last initial (adamc@) is dropped and not tried.
    assert "adamc@xmtconstruction.ca" not in [
        c["email"] for c in leads[2].candidates
    ]
    assert all(c["localpart"] != "adamc" for c in leads[2].candidates)
    assert [lead.candidates[0]["email"] for lead in leads if lead.email_handling == "provided_owner_address"] == [
        "pierresr@ottawadrivewayexperts.com",
        "lanas@thisiswhyweclean.com",
        "adam.c@xmtconstruction.ca",
        "danko@puremaids.ca",
        "steve@stellis.ca",
    ]
    assert leads[6].candidates[0]["email"] == "kal@papaplumbing.ca"


def test_no_email_still_guesses_from_website(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(path, ["owner_name", "website"], [["John Doe", "https://acme.com"]])
    lead = load_leads(str(path))[0]
    assert lead.email_handling == "guessed"
    assert len(lead.candidates) == 8


def test_limit_and_domain_filter(tmp_path):
    path = tmp_path / "leads.csv"
    write_csv(
        path,
        ["owner_name", "website"],
        [
            ["John Doe", "https://a.com"],
            ["Jane Roe", "https://b.com"],
            ["Sam Lee", "https://a.com"],
        ],
    )
    assert len(load_leads(str(path), limit=2)) == 2
    filtered = load_leads(str(path), domain_filter="a.com")
    assert [lead.owner_name for lead in filtered] == ["John Doe", "Sam Lee"]
