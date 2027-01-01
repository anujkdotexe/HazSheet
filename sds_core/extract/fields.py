"""Field definitions for one SDS. Plain data only, so any system can use the JSON."""
from dataclasses import asdict, dataclass, field

DATE_FORMAT = "%m/%d/%Y"
NUMBER_TYPES = ("Mfr Part Number", "Mfr Alias", "Other Number")
PRODUCT_NUMBER_TYPE = "Mfr Part Number"
JURISDICTION_SOURCES = ("stated", "section15_or_top", "manufacturer_address")
CONTAINERS = ("Single", "Kit")
FORMAT_TYPES = ("16-section", "older", "unclear")
STATUSES = ("Ready", "Needs Review", "Not an SDS", "Failed")
# What a case memory lesson may be about.
LESSON_FIELD_NAMES = (
    "doc_type", "title", "manufacturers", "suppliers", "languages", "jurisdiction_evidence", "revision_date",
    "revision_date_kind", "version_number", "numbers", "sds_identifiers", "container", "has_exposure_scenario",
    "starting_page", "format_type", "sections_found", "incomplete", "doubts",
)
SAME_FILE_CHECK = "same_file"  # doubt origin of the "Same file as <name>" note on a repeated file
CASE_TYPES = ("Repeat", "Possible repeat")  # values of the record's case_type (empty when no special case)
CASE_TYPE_REPEAT = "Repeat"  # a file whose content repeats an earlier listed file, or an SDS repeated in one file (older records)
CASE_TYPE_POSSIBLE_REPEAT = "Possible repeat"  # a file whose cleaned text is highly similar to an earlier listed file
REPEAT_REVIEW_CHECK = "repeat_file_check"  # mandatory review origin on a repeat row
REPEAT_IN_FILE_CHECK = "repeat_in_file_check"  # the same SDS printed again inside one file
NEAR_DUPLICATE_CHECK = "near_duplicate_check"  # mandatory review origin on a near-identical copy of an earlier file
POSSIBLE_REPEAT_CHECK = "possible_repeat_check"  # mandatory review origin on a possible duplicate of an earlier file


@dataclass
class Value:
    """One extracted value with its evidence."""
    value: str | None = None       # standardised value
    as_written: str | None = None  # text exactly as in the PDF
    page: int | None = None        # page within this SDS, from 1
    quote: str | None = None       # supporting text
    basis: str = "explicit"


@dataclass
class Number:
    """An entry in Names / Numbers."""
    type: str
    value: Value
    label: str | None = None  # label in the PDF, such as "Cat. No."


@dataclass
class JurisdictionEvidence:
    """One jurisdiction evidence item listed by the model."""
    kind: str
    value: Value


# Run bookkeeping keys attached to output record dicts by runtime/API layers, not part of SdsRecord.
_RUN_BOOKKEEPING_KEYS = frozenset({"file_number", "file_hash", "file_id"})
# Fields records saved by earlier versions still carry; dropped when such a record is read.
_RETIRED_KEYS = frozenset({"excluded_pages"})


@dataclass
class SdsRecord:
    file_name: str
    page_from: int
    page_to: int

    doc_type: str = "SDS"
    title: Value = field(default_factory=Value)  # product name
    manufacturers: list[Value] = field(default_factory=list)
    suppliers: list[Value] = field(default_factory=list)
    languages: list[Value] = field(default_factory=list)
    jurisdiction: Value = field(default_factory=Value)
    jurisdiction_source: str | None = None
    jurisdiction_evidence: list[JurisdictionEvidence] = field(default_factory=list)
    revision_date: Value = field(default_factory=Value)  # value is MM/DD/YYYY
    revision_date_kind: str | None = None
    version_number: Value = field(default_factory=Value)
    numbers: list[Number] = field(default_factory=list)
    # Form field "Document Number". A list so that conflicts are kept.
    sds_identifiers: list[Value] = field(default_factory=list)

    # These five are None on a Not an SDS record (they are SDS form defaults, so a non-SDS has none).
    container: str | None = "Single"

    has_exposure_scenario: bool | None = False
    starting_page: int | None = None  # exposure scenario only

    format_type: str | None = "unclear"
    sections_found: int | None = None
    incomplete: bool | None = False
    multiple_sds_checked: bool = False
    boundary_verdict: str | None = None
    boundary_details: str | None = None
    kit_id: str | None = None  # links a kit record and its components
    kit_role: str | None = None  # "Kit" or "Component"
    kit_cover_pages: list[int] = field(default_factory=list)  # kit record only
    case_type: str | None = None  # the agent's: "Repeat" or "Possible repeat" of something read before; else empty

    doubts: list[str] = field(default_factory=list)  # raised by the extractor
    doubt_origins: list[dict] = field(default_factory=list)
    conversion_events: list[dict] = field(default_factory=list)
    status: str | None = None
    review_reasons: list[str] = field(default_factory=list)
    review_origins: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SdsRecord":
        data = dict(data)
        for key in (*_RUN_BOOKKEEPING_KEYS, *_RETIRED_KEYS):
            data.pop(key, None)
        for name in ("title", "jurisdiction", "revision_date", "version_number"):
            if name in data:
                data[name] = Value(**data[name])
        for name in ("manufacturers", "suppliers", "languages", "sds_identifiers"):
            if name in data:
                data[name] = [Value(**item) for item in data[name]]
        if "numbers" in data:
            data["numbers"] = [Number(**{**n, "value": Value(**n["value"])})
                               for n in data["numbers"]]
        if "jurisdiction_evidence" in data:
            data["jurisdiction_evidence"] = [
                JurisdictionEvidence(**{**je, "value": Value(**je["value"])})
                for je in data["jurisdiction_evidence"]
            ]
        return cls(**data)
