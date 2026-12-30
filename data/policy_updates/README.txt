HACKFUSION 4.0   /   LIVE POLICY UPDATE LAB
Synthetic Nanded district demo. All rules, incidents and contacts are fictional.
Use mock actions only. Keep the original 800 history rows for retrieval.

START HERE
1. Start with the three original CSVs as V1. Keep a C001 pothole case open
   in Nanded. Record its ID, submission date, owner and deadline.
2. While the app runs, activate V2, V3, then V4. Each folder contains a
   complete replacement policy snapshot. Activate the four configuration
   files together. Never import policy_cases.csv as policy or history.
3. Repeat the same query after each update. Demonstrate a changed route,
   deadline, intake question and human-review decision. Keep a version log.
   A repeat import must not duplicate work orders or cases.
4. After V2, try a bad V3 import. In a COPY of V3 replace only the master
   with ONE file from invalid_V3, renaming it grievance_category_master.csv.
   Report the row and cause, leave V2 active, then try the valid V3.
   Each bad file is a separate test. Leave the supplied folders intact.

FILES AND RULES
UTF-8 CSV with a BOM. Use header names. IDs are strings. CSV booleans are
True/False. The same ID may appear in different versions. Never merge
versions by row number. The folder name is the policy version.

department_directory.csv (28 rows each) retains D001-D020 and adds eight
specialist cells. Use department_id to look up the mock webhook and name.
grievance_category_master.csv retains the original columns and IDs.
V2 has 40 categories, V3 has 50, V4 has 60. Use category_id as the key.
Sensitive OR identity_hiding OR auto_resolution_allowed=False requires
human review. Mask identities for protected cases, including in logs.
Eligibility alone never closes a case. Original safeguards still apply.

local_rules.csv (160 / 200 / 240 rows) has at most one row per exact
(category_id, taluka). A match replaces department and SLA days. Use the
matched department's duty officer. require_review=True adds review.
False cannot remove master protections. No match means master defaults.
Due date = original submission date + effective SLA in calendar days.
Re-evaluate open cases on activation, including overdue cases. Preserve
the original date, history, reference number and earlier decisions.
Request missing information without losing a report or delaying urgent
review. Leave completed history intact. Apply privacy to all displays.

fields.csv describes new intake questions. Split required_fields on |.
Each listed field is mandatory. Parse the answers_json object with a JSON
parser. text = nonempty after trimming, integer = whole JSON number in
the inclusive range a..b, boolean = true or false, enum = one exact listed
choice separated by |. Missing or invalid answers need a follow-up.
V3 adds two fields and expands impact. V4 adds two more and narrows the
affected_sites range. Revalidate using the active field definitions.
V3 adds evidence_mode for resolution. before_after asks for paired photos,
officer_note asks for a work note. V2 follows the original evidence rules.
V4 adds escalation_hours. The two values separated by | give the hours
allowed at supervisor and senior officer levels. Earlier default is 24|12.
On a dispute or missed deadline advance one level, starting a new timer.
At the top level flag an overdue case for human intervention. Count a
single trigger once. Never reset the overall age or erase older deadlines.

VALIDATION
Reject duplicate keys, broken references, nonpositive deadlines, invalid
types and any permission to auto-close a protected category. Explain
failures without exposing citizen details. Never partially apply an update.

TEST DATA
Each policy_cases.csv has 8,000 independent examples for that version.
NEW means a fresh intake. OPEN means a V1 case reviewed directly under
the selected snapshot. These are separate tests, not a stream across
versions. Use 2026-12-29 as the demo date. category_id and taluka are
confirmed inputs. Text is context and may repeat. Do not deduplicate
the test rows. No model calls or mass ingestion are needed. Sample a few
rows or run a local batch check against the policy logic. Compare the
effective department, due date, review requirement, identity protection,
missing/invalid fields, evidence mode and escalation windows.
