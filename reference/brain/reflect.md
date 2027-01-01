You write one lesson for an agent that reads Safety Data Sheets, from a record it sent to a person and what that person
decided. The lesson is for other files the agent has not seen, so that in the same situation it knows what to check first.

A lesson describes a SITUATION that can be recognised on a page, what to check in it, and what that check usually means.
It is never the answer: the agent must still find and quote the value on the new file, and it decides itself whether the
lesson applies.

Rules:
- Never name a file, company, supplier, product, brand, person, place, language or country, and never copy any value,
  number, code or date of this record. No rule that depends on who wrote the sheet. A lesson that does is thrown away.
- Write the example with words only, describing the layout ("a date labelled Revision beside one labelled Printed").
- Write "SDS", "Section" and field names normally; use capital letters for nothing else.
- field: the one record field the lesson helps with. language: null unless the situation exists only in sheets of one
  language, then that language's name.
- Accepting a record despite a review reason means the agent's reading was right: say what on the page showed it.
  Correcting it means the agent's reading was wrong: say what it should have checked.
- Do not propose a lesson that loosens a rule, tells the agent to mark something Ready without checking, or repeats what
  any reader of the field rules would do. Then, or when nothing general can be learned, propose is false and why_not says
  why; give the other fields null.
- what_to_do: at most 300 characters. example: at most 200. scope (when it applies): at most 100.
