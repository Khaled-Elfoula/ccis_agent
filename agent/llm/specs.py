"""The tool definitions, written once as provider-neutral JSON Schema."""

from agent.llm.types import ToolSpec
from agent.names import DISPLAY_CAP

MAX_LIMIT = 20
DEFAULT_LIMIT = 5
CALENDAR_LIMIT = 20

SEARCH_KB = ToolSpec(
    name="search_kb",
    description=(
        "Search the College of Computer and Information Sciences knowledge base: college overview and "
        "departments, admission steps, transfer conditions, forms and regulations, and the college's "
        "contact details and academic affairs agency. Use it for general factual questions about the "
        "college before answering; do not answer such questions from memory. For a list of degree "
        "programmes, or for one programme's admission conditions, use list_programs instead. "
        "Queries may be Arabic or English. "
        "Returns a ranked list of passages, each with the passage text, the page title, the source_url to "
        "cite and the scraped_at date to check for staleness. "
        "Returns {\"error\": ...} when nothing matches, which means you must not invent an answer."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What to look for, as a few keywords or a short phrase in the user's language.",
            },
            "lang": {
                "type": "string",
                "enum": ["ar", "en"],
                "description": "Restrict results to Arabic or English pages. Omit to search all pages.",
            },
            "limit": {
                "type": "integer",
                "description": f"How many passages to return, 1 to {MAX_LIMIT}. Default {DEFAULT_LIMIT}.",
            },
        },
        "required": ["query"],
    },
)

LIST_PROGRAMS = ToolSpec(
    name="list_programs",
    description=(
        "List the college's degree programmes from its three program pages: every bachelor, "
        "master and PhD programme, with its department. Use it whenever the user asks what "
        "programmes the college offers, or asks about the programmes of one department or one "
        "level. Return every programme the tool gives; do not answer with only one when several "
        "match. Set include_requirements only when the user asks about admission conditions."
    ),
    parameters={
        "type": "object",
        "properties": {
            "level": {
                "type": "string",
                "enum": ["bachelor", "master", "phd"],
                "description": "Optional level: bachelor, master or phd. Omit for all levels.",
            },
            "department": {
                "type": "string",
                "enum": ["CS", "CE", "IT", "SE", "IS", "shared"],
                "description": (
                    "Optional department: CS, CE, IT, SE, IS, or shared for a joint programme. "
                    "Omit for every department."
                ),
            },
            "include_requirements": {
                "type": "boolean",
                "description": (
                    "Include each programme's admission conditions. Use it only when the user asks "
                    "about admission requirements."
                ),
            },
        },
        "required": [],
    },
)

GET_CALENDAR = ToolSpec(
    name="get_calendar",
    description=(
        "Look up university dates and academic deadlines: the start and end of study, holidays, the "
        "final exam periods and the summer term from the academic calendar page, and the student "
        "academic movements (add/drop, course withdrawal, withdrawal from the university, postponing a "
        "term, absence excuses, internal transfer, exemption, final and make-up exams, holidays) from the "
        "academic-movements table. Use it for every date or deadline question; never answer one from "
        "memory. "
        "Returns rows {title, term, academic_year, kind, start_date, end_date, weekdays, date_hijri, "
        "note, page_updated, status, is_current_term, relevance, source_url, scraped_at}, where kind is "
        "action, holiday, semester_start or exam, status is past, open_now or upcoming, and relevance is "
        "current_term_upcoming, current_term_past or other_term. Rows of the current term come first. "
        "A row that is open now carries days_left_until_end and an upcoming row carries "
        "days_until_start; a row with no date has status null and its text in note. "
        "Give the status first, with the weekday and the date, and never compute a date or a count of "
        "days yourself. Mention page_updated only when the result carries stale=true. "
        "Set upcoming_only=true to leave out rows that have already ended. "
        "Returns {\"error\": \"no matching calendar events\"} when nothing matches: say the date is not on "
        "the university calendar and do not guess. "
        "Returns {\"error\": \"calendar is empty\"} when neither page has been downloaded yet."
    ),
    parameters={
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "description": (
                    "What to look for, e.g. بداية الدراسة, الاختبارات النهائية, إجازة, "
                    "الاعتذار عن مقرر, الانسحاب من الجامعة, الحذف والإضافة, تأجيل الفصل, "
                    "عذر غياب, تحويل داخلي, اختبار بديل, إعفاء. Arabic or English; omit for every row."
                ),
            },
            "term": {
                "type": "string",
                "description": "Optional term, e.g. الفصل الدراسي الأول or الفصل الصيفي. Omit for all terms.",
            },
            "year": {
                "type": "string",
                "description": "Optional academic year, e.g. 2026-2027. Omit for the stored year.",
            },
            "upcoming_only": {
                "type": "boolean",
                "description": "When true, leave out rows that have already ended.",
            },
        },
        "required": [],
    },
)

FIND_CONTACT = ToolSpec(
    name="find_contact",
    description=(
        "Look up a college member by name and return their contact details: rank, department, office "
        "(building and room), email and the profile link. Arabic spelling variants, English spellings, "
        "missing middle names and titles such as د. or أ.د. are handled. "
        "Always returns {matches: [{name, rank, department, building, room, email, profile_url}], "
        "match_count, ambiguous, layer, confirmed}. layer is exact, partial, fuzzy or override; fuzzy "
        "matches are not confirmed. "
        "When match_count is more than 1 the result is ambiguous: list EVERY name in matches with its "
        "department and rank and ask which one the user means; never pick one yourself. When match_count "
        f"is more than {DISPLAY_CAP}, matches is capped at {DISPLAY_CAP}: ask for the first name or the "
        "department. "
        "Returns {\"error\": ...} when nobody matches, which means you must say you could not find that "
        "person instead of inventing contact details."
    ),
    parameters={
        "type": "object",
        "properties": {
            "person_or_role": {
                "type": "string",
                "description": "The name of the person, in Arabic or English, as the user wrote it.",
            },
        },
        "required": ["person_or_role"],
    },
)

GET_OFFICE_HOURS = ToolSpec(
    name="get_office_hours",
    description=(
        "Return a faculty member's published office hours, read from their profile page. "
        "Read-only: it never books, reserves or sends anything, and it does not estimate or compute "
        "free times. "
        "Returns {faculty, office_hours: [{day, start, end}]}, plus day when the user asked for one "
        "day; unreadable_rows counts published rows whose times could not be read. "
        "When the doctor has no published office hours at all it returns {no_office_hours: true, "
        "faculty, email, office, profile_url} instead, so you can give their email and office. "
        "When the name matches more than one person it returns {matches, match_count, ambiguous, layer, "
        "confirmed} with no hours: list every name and ask which one. Returns {\"error\": ...} when "
        "nobody matches."
    ),
    parameters={
        "type": "object",
        "properties": {
            "faculty_name": {
                "type": "string",
                "description": "The faculty member's name in Arabic or English, as the user wrote it.",
            },
            "day": {
                "type": "string",
                "description": (
                    "Optional day name, English or Arabic, e.g. Sunday or الأحد. Omit for the whole week."
                ),
            },
        },
        "required": ["faculty_name"],
    },
)

FIND_COURSE = ToolSpec(
    name="find_course",
    description=(
        "Look up a course in the Software Engineering department catalog. The query may be a code in any "
        "form ('هاب312', '312 هاب', 'هاب ٣١٢', 'hab 312') or words from the course name or description. "
        "One exact code returns everything: the code as written, the name, the level, the hours broken "
        "down (credit, lecture, lab and tutorial), the prerequisites (codes, or a minimum credit-hour "
        "requirement), the co-requisites, the description, and 'unlocks', the codes of the courses that "
        "list this code as a prerequisite. "
        "A null name means the catalog does not list a name for that course: say the name is not listed "
        "and give the description, never guess a name. "
        "Several matches return code, name, credit hours, a short description and the source. "
        "Every result includes source_url and scraped_at. "
        "Returns {\"error\": \"no matching course\"} when nothing matches."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "A course code or words from the course name or description.",
            },
            "level": {
                "type": "string",
                "enum": ["bachelor", "graduate"],
                "description": "Optional level filter.",
            },
        },
        "required": ["query"],
    },
)

LIST_COURSES = ToolSpec(
    name="list_courses",
    description=(
        "List the Software Engineering catalog's courses as code, name, credit hours and level, for one "
        "level or for both. Use it to show what a level offers, not to answer a question about one course "
        "(use find_course for that). A null name means the catalog does not list one."
    ),
    parameters={
        "type": "object",
        "properties": {
            "level": {
                "type": "string",
                "enum": ["bachelor", "graduate"],
                "description": "Optional level: bachelor or graduate. Omit for both.",
            },
        },
        "required": [],
    },
)

DRAFT_EMAIL = ToolSpec(
    name="draft_email",
    description=(
        "Draft a ready-to-send email to a contact about a student's case, in Arabic or English. "
        "Pass the recipient exactly as find_contact or a college page gave it: an email address, or a "
        "person's name for the tool to resolve. An email that is not in the sources is refused. The body "
        "keeps the placeholders [Your name] and [Your ID] for the student to fill in, and the agent never "
        "sends the email itself. Returns {subject, body}."
    ),
    parameters={
        "type": "object",
        "properties": {
            "to": {
                "type": "string",
                "description": "The recipient: an email from find_contact, a person's name, or the office name and page link.",
            },
            "case_summary": {
                "type": "string",
                "description": "One short line on what the student needs, in the language of the draft.",
            },
            "lang": {
                "type": "string",
                "enum": ["ar", "en"],
                "description": "Language of the draft: ar for Arabic, en for English.",
            },
        },
        "required": ["to", "case_summary", "lang"],
    },
)

HANDOFF = ToolSpec(
    name="handoff",
    description=(
        "Hand a case to a person or office: petitions, exceptions, grade appeals, withdrawals after the "
        "deadline, academic warnings, discipline, or anything the sources do not cover. "
        "Give the reason in one sentence and the contact from find_contact or a college page. "
        "When an office has no published email, pass the office name and its page link and say the email was "
        "not found. An email that is not in the sources is refused. "
        "Returns {message} with the reason, the contact and a ready email template that keeps "
        "the placeholders [Your name] and [Your ID]."
    ),
    parameters={
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "One sentence on why this case needs a person, in the user's language.",
            },
            "contact": {
                "type": "string",
                "description": "The contact from find_contact, or the office name with its page link.",
            },
            "lang": {
                "type": "string",
                "enum": ["ar", "en"],
                "description": "Language of the template: ar for Arabic, en for English.",
            },
        },
        "required": ["reason", "contact", "lang"],
    },
)

TOOL_SPECS: list[ToolSpec] = [
    SEARCH_KB,
    GET_CALENDAR,
    FIND_CONTACT,
    GET_OFFICE_HOURS,
    FIND_COURSE,
    LIST_COURSES,
    DRAFT_EMAIL,
    HANDOFF,
    LIST_PROGRAMS,
]
