# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.


import pytest
from django.conf import settings as django_settings

from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_service, qa_grounding, qa_service

# A catalogue's own identifier vocabulary, as a host would configure it. The module ships none.
EXAMPLE_IDENTIFIERS = [
    r"INR(?P<cell_format>18650|21700)-(?P<cell_model>[A-Z0-9]+)",
    r"XT(?:30|60|90)[A-Z]?",
    r"18650|21700",
    r"50(?:GB|[SE])|40(?:T|PL)",
]


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("Cena 21700 zł", ["21700"]),
        ("Zestaw 18650 sztuk", ["18650"]),
        ("Moc 40T w zestawie", ["40"]),
        ("model 50S", ["50"]),
        ("21700 mAh", ["21700"]),
        ("XT60", []),
        ("INR21700-40T", ["40"]),
    ],
)
def test_number_warnings_are_unchanged_with_grounding_off(text, numbers):
    """No grounding sources, no identifiers: NUMBER_NOT_IN_FACTS is what develop produced."""
    warned = [warning["span"]["text"] for warning in qa_service.number_warnings(text, set())]
    assert warned == numbers


def test_number_warnings_ignore_the_identifier_setting(settings):
    settings.ENRICHMENT_GROUNDING_IDENTIFIERS = EXAMPLE_IDENTIFIERS
    warned = [warning["span"]["text"] for warning in qa_service.number_warnings("Cena 21700 zł", set())]
    assert warned == ["21700"]


def test_no_identifiers_without_the_setting():
    assert list(qa_grounding.identifiers("Samsung 50S INR21700-40T XT60")) == []


@pytest.mark.parametrize(
    ("text", "identifier"),
    [
        ("Samsung 50S", "50S"),
        ("21700", "21700"),
        ("Samsung 50E 21700", "21700"),
        ("INR21700-40T", "INR21700-40T"),
        ("INR21700-50E", "INR21700-50E"),
        ("18650", "18650"),
        ("XT60", "XT60"),
    ],
)
def test_configured_identifiers_are_recognized(settings, text, identifier):
    settings.ENRICHMENT_GROUNDING_IDENTIFIERS = EXAMPLE_IDENTIFIERS
    assert identifier in {token.text for token in qa_grounding.identifiers(text)}


@pytest.mark.parametrize("text", ["21700 mAh", "18650 Wh", "21700 mm", "21700 W", "18650 km"])
def test_a_number_with_a_known_unit_is_a_quantity_not_an_identifier(settings, text):
    settings.ENRICHMENT_GROUNDING_IDENTIFIERS = EXAMPLE_IDENTIFIERS
    assert list(qa_grounding.identifiers(text)) == []


def test_named_groups_become_parts(settings):
    settings.ENRICHMENT_GROUNDING_IDENTIFIERS = EXAMPLE_IDENTIFIERS
    (token,) = qa_grounding.identifiers("INR21700-40T")
    assert token.parts == ("21700", "40T")


@pytest.mark.parametrize("text", ["21700 W", "18650 km", "48V", "50s", "20Ah"])
def test_number_still_checked_when_it_is_a_quantity(text):
    assert list(qa_service.number_warnings(text, set()))


def source_for(proposal):
    snippets = {
        "EXACT": ("EXACT", "default", "48 V, 20 Ah"),
        "SIBLING": ("OTHER", "default", "48 V, 20 Ah"),
        "WRONG_UNIT": ("WRONG_UNIT", "default", "48 W, 20 Ah"),
        "CAPACITY_ONLY": ("CAPACITY_ONLY", "default", "20 Ah"),
        "CONFLICT": ("CONFLICT", "default", "48 V / 60 V, 20 Ah"),
        "WRONG_CHANNEL": ("WRONG_CHANNEL", "other", "48 V, 20 Ah"),
        "AGE": ("AGE", "default", "Recommended for 8–10 years"),
        "AGE_WRONG": ("AGE_WRONG", "default", "8 W and 10 Ah"),
        "IDENTIFIER": ("IDENTIFIER", "default", "Samsung 50S"),
        "FEATURE_SET": ("FEATURE_SET", "default", "Manufacturer class: city bike"),
    }
    if proposal.subject_ref in snippets:
        sku, channel, excerpt = snippets[proposal.subject_ref]
        return [
            {
                "subject_ref": sku,
                "channel": channel,
                "source_ref": "catalogue/spec",
                "excerpt": excerpt,
                "field": proposal.target_locator.get("feature_idx"),
                "featureset_idx": "city_bike",
            }
        ]
    return []


@pytest.fixture
def grounding_provider(settings):
    settings.ENRICHMENT_GROUNDING_SOURCES = {"pim": f"{__name__}.source_for"}
    settings.ENRICHMENT_GROUNDING_UNITS = {"battery_voltage": "V", "age_range": "years"}
    settings.ENRICHMENT_GROUNDING_IDENTIFIERS = EXAMPLE_IDENTIFIERS
    settings.ENRICHMENT_GROUNDING_MODE = "enforce"


def intake(sku, value, *, feature_idx="battery_config", kind="attribute_value", external_ref=""):
    return proposal_service.intake(
        target_module="pim",
        subject_ref=sku,
        target_kind=kind,
        target_locator={"channel": "default", "feature_idx": feature_idx},
        proposed_value=value,
        external_ref=external_ref,
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
@pytest.mark.parametrize(
    ("sku", "value", "should_warn"),
    [
        ("EXACT", "48V 20Ah", False),
        ("EXACT", "48V/20Ah lithium battery", False),
        ("CAPACITY_ONLY", "48V/20Ah lithium battery", True),
        ("CONFLICT", "48V/20Ah lithium battery", True),
        ("SIBLING", "48V 20Ah", True),
        ("WRONG_UNIT", "48V 20Ah", True),
        ("WRONG_CHANNEL", "48V 20Ah", True),
        ("AGE", "8-10 years old", False),
        ("AGE_WRONG", "8-10 years old", True),
        ("IDENTIFIER", "Samsung 50S", False),
        ("UNKNOWN", "Samsung 50S", True),
    ],
)
def test_evidence_is_tied_to_variant_unit_and_range(sku, value, should_warn):
    proposal = intake(sku, {"text": value})
    assert bool(proposal.warnings) is should_warn
    assert {warning["code"] for warning in proposal.warnings} <= {"NO_EVIDENCE"}


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_typed_quantity_still_needs_source():
    assert not intake("EXACT", {"value": "48"}, feature_idx="battery_voltage").warnings
    assert intake("WRONG_UNIT", {"value": "48"}, feature_idx="battery_voltage").warnings


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
@pytest.mark.parametrize("text", ["", "kids only", "in the range of 8 to 10", "20 Ah"])
def test_unparsed_age_range_never_passes_for_matching_unrelated_text(text):
    proposal = intake("AGE", {"text": text}, feature_idx="age_range")
    assert proposal.warnings[0]["code"] == "NO_EVIDENCE"


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_module_other_channels_keep_their_existing_checks(settings):
    settings.ENRICHMENT_GROUNDING_CHANNELS = {"pim": ["store"]}
    proposal = intake("UNKNOWN", {"featureset_idx": "city_bike"}, kind="feature_set")
    assert proposal.warnings == []
    assert qa_service.recheck(proposal).standard_checked_at is None


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_feature_set_recheck_makes_outcome_explicit_and_bulk_excludes_missing_evidence(admin_user):
    supported = intake("FEATURE_SET", {"featureset_idx": "city_bike"}, kind="feature_set")
    unsupported = intake("UNKNOWN", {"featureset_idx": "city_bike"}, kind="feature_set")

    qa_service.recheck(supported)
    qa_service.recheck(unsupported)
    assert supported.standard_checked_at is not None
    assert unsupported.warnings[0]["code"] == "NO_EVIDENCE"

    result = proposal_service.bulk_accept({"module": "pim"}, user=admin_user)
    assert result["applied"] == [supported.pk]
    assert result["failed"] == []
    # Legacy rows can have no saved warnings. Explicit-ID bulk callers must still revalidate.
    ContentProposal.objects.filter(pk=unsupported.pk).update(warnings=[])
    assert proposal_service.apply_many([unsupported.pk], user_id=admin_user.pk)["failed"] == [unsupported.pk]
    unsupported.refresh_from_db()
    assert unsupported.status == "pending"


@pytest.fixture
def variant_evidence(settings):
    settings.ENRICHMENT_GROUNDING_SOURCES = {"pim": f"{__name__}.variant_source"}
    return settings


def variant_source(proposal):
    return [
        {
            "subject_ref": proposal.subject_ref,
            "channel": "default",
            "field": proposal.target_locator["feature_idx"],
            "source_ref": "catalogue/spec",
            **record,
        }
        for record in getattr(django_settings, "TEST_VARIANT_RECORDS", [])
    ]


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter")
@pytest.mark.parametrize(
    ("claim", "excerpt", "grounded"),
    [
        ("0.75 kW", "750 W", True),
        ("0.75 kW", "700 W", False),
        (".75 kW", "700 W", False),
        ("7.5e2 W", "700 W", False),
        ("6.5 in", "165.1 mm", True),
        ('6.5"', "16.51 cm", True),
        ("1 inch", "25.4 mm", True),
        ("15.5 mph", "25 km/h", True),
        ("15.5 mph", "24.9 km/h", True),
        ("15.5 mph", "26 km/h", False),
        ("25 kph", "25 km/h", True),
        ("25 kph", "24.9 km/h", False),
        ("25 km/h", "24.9 km/h", False),
        ("1.5 kWh", "1500 Wh", True),
        ("20 Ah", "20000 mAh", True),
        ("1.5 m", "1500 mm", True),
        ("1 mi", "1.609344 km", True),
        ("1 mile", "1.609344 km", True),
        ("2 miles", "3.218688 km", True),
        ("5 kg", "5000 g", True),
        ("2 lb", "0.90718474 kg", True),
        ("2 lbs", "0.90718474 kg", True),
        ("1 km", "1000 m", False),
        ("15.5–16.2 mph", "25–26 km/h", True),
        ("-6.5 in", "165.1 mm", False),
        ("-6.5 in", "-165.1 mm", True),
    ],
)
def test_unit_conversion(variant_evidence, claim, excerpt, grounded):
    variant_evidence.TEST_VARIANT_RECORDS = [{"excerpt": excerpt}]
    proposal = intake("EXACT", {"data": {"details": [{"value": claim}]}})
    assert qa_service.has_no_evidence(proposal.warnings) is not grounded


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter")
def test_equivalent_source_units_do_not_conflict(variant_evidence):
    variant_evidence.TEST_VARIANT_RECORDS = [{"excerpt": "750 W / 0.75 kW"}]
    assert not qa_service.has_no_evidence(intake("EXACT", {"text": "0.75 kW"}).warnings)
    variant_evidence.TEST_VARIANT_RECORDS = [{"excerpt": "750 W / 0.76 kW"}]
    assert qa_service.has_no_evidence(intake("EXACT", {"text": "0.75 kW"}).warnings)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter")
def test_typed_source_quantities(variant_evidence):
    variant_evidence.TEST_VARIANT_RECORDS = [
        {"excerpt": "Manufacturer values", "quantities": [None, {"value": "NaN", "unit": "V"}, {"unit": "V"}]},
        {"excerpt": "", "quantities": [{"value": "750", "unit": "W"}]},
        {"excerpt": "", "quantities": {"value": "12", "unit": "V"}},
        {"excerpt": "", "channel": "other", "quantities": [{"value": "48", "unit": "V"}]},
    ]
    assert not qa_service.has_no_evidence(intake("EXACT", {"value": "0.75", "unit": "kW"}).warnings)
    assert qa_service.has_no_evidence(intake("EXACT", {"value": "48", "unit": "V"}).warnings)
    assert qa_service.has_no_evidence(intake("EXACT", {"value": "12", "unit": "V"}).warnings)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter")
def test_configured_field_types_bare_excerpt(variant_evidence):
    variant_evidence.ENRICHMENT_GROUNDING_UNITS = {"battery_voltage": "V"}
    variant_evidence.TEST_VARIANT_RECORDS = [{"excerpt": "Voltage: 48"}]
    assert not intake("EXACT", {"value": 48}, feature_idx="battery_voltage").warnings
    assert qa_service.has_no_evidence(intake("EXACT", {"value": 49}, feature_idx="battery_voltage").warnings)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter")
def test_structured_bare_number_requires_an_exact_field_bound_match(variant_evidence):
    variant_evidence.TEST_VARIANT_RECORDS = [
        {"excerpt": "Count: 48.0"},
        {"excerpt": "49", "field": "another"},
        {"excerpt": "49", "subject_ref": "OTHER"},
        {"excerpt": "49", "channel": "other"},
        {"excerpt": "The kit includes 47 pieces and weighs 46 kg."},
        {"excerpt": "", "quantities": [{"value": "45.0", "unit": "W"}]},
    ]
    assert not intake("EXACT", {"value": 48}).warnings
    assert not intake("EXACT", {"value": "47.0"}).warnings
    assert not intake("EXACT", {"value": 46}).warnings
    assert not intake("EXACT", {"value": 45}).warnings
    assert qa_service.has_no_evidence(intake("EXACT", {"value": 49, "text": "Verified"}).warnings)
    assert qa_service.has_no_evidence(intake("EXACT", {"value": 48}, feature_idx="").warnings)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_structured_age_range_keeps_implicit_unit():
    assert not intake("AGE", {"value": "8–10"}, feature_idx="age_range").warnings


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter")
def test_structured_quantity_range_keeps_explicit_unit(variant_evidence):
    variant_evidence.TEST_VARIANT_RECORDS = [{"excerpt": "48–60 V"}]
    assert not intake("EXACT", {"value": "48–60", "unit": "V"}).warnings
    assert qa_service.has_no_evidence(intake("EXACT", {"value": "48–70", "unit": "V"}).warnings)
