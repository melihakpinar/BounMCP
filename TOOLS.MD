# BounMCP tool catalog

An MCP server for Boğaziçi students. The MCP does not query the live site. A periodic ingest job fills a local DB (a mock copy of registration's data) from the sources below, and the tools query only that DB.

Sources were explored on 2026-10-30. Every endpoint below was called with `curl`, without logging in.

Status markers: "OK" means it works with no login or captcha. "Caveat" means it works but has a limit or an open question, described in the note. "Derived" means there is no direct source; the data is computed from other tables in the DB.

## 0. Data sources

`registration.bogazici.edu.tr/login/` is a React SPA that calls the old ASP pages in the background. Those pages are all public and can be called directly. Encoding is windows-1254 for `/scripts/*.asp` and utf-8 for `/buis/*.aspx`.

| ID | Endpoint | Contents | Status |
|---|---|---|---|
| S1 | `GET /scripts/sch.asp?donem={YYYY/YYYY-N}&kisaadi={PREFIX}&bolum={DEPT NAME}` | Every section a department offers in a term: Code.Sec, course name, Cr, ECTS, instructor, Days, Hours, delivery method, final exam location, rooms, final exam date, final exam slot, "Required for Dept.", "Departments", LAB/P.S. rows, and the slot-to-time table | OK. Caveat: `bolum` must match exactly; a wrong or empty value returns 0 rows. Term suffix: `-1` fall, `-2` spring, `-3` summer. The dropdown goes back to 2014/2015; 2015/2016-1 was tested and works |
| S2 | `GET /scripts/ectsdepsel.asp` | 83 `(kisaadi, department name)` pairs, which are all the parameters S1 needs | OK (S1 tested with MATH, EE, HIST, TK, HUM, YADYOK, POLS, AD, EC and others) |
| S3 | `GET /scripts/ects.asp?bolum={PREFIX}` | The full course catalog for a prefix, including courses not currently offered: code, name, credits, ECTS | OK |
| S4 | `GET /scripts/prerequisitecheck.asp?abbr={PREFIX}&code={NUM}` | Prerequisites, corequisites, and the "GPA / Senior / Junior / Consent" condition table | OK. Caveat: a course can have several rows (MATH202 has `MATH101;MATH131;` and `MATH201;MATH221;`). Reading `;` as OR and separate rows as AND still needs to be checked against the catalog text |
| S5 | `GET /scripts/quotasearch.asp?abbr=&code=&section=&donem=` | Max. classroom capacity, departmental quotas (Department/Statu/Quota), class quotas (1st year, 2nd year, ...), the "This course is open only for ..." restriction, Consent Of Instructor, Unlimited | OK. The `Current` column changes live, so ingest drops it |
| S6 | `GET /scripts/schedule/coursedescription.asp?course=CMPE362&section=01&term=2026/2027-1` | Link to the syllabus PDF | OK |
| S7 | `GET /scripts/instructor/coursedescriptions/{YYYY-YYYY-N}/{PREFIX}{NUM}{SEC}.PDF` | Syllabus PDF (e.g. `2026-2027-1/CMPE36201.PDF`) | OK. Caveat: 404 if the instructor never uploaded one. Prefixes shorter than 4 characters are padded with `_` (`EC__10101.PDF`) |
| S8 | `POST /scripts/danismanlisteleri.asp` body `bolum={TR department name}` (cp1254) | Advisor list: responsibility (e.g. "3-4 Dönem", "yan dal", "HAZIRLIK", "MASTER"), title and name, phone extension, room, email. 88 departments | OK |
| S9 | `GET /buis/General/CourseFinalProgram.aspx` | Final exam schedule: date, slot (09-12 / 12-15 / 15-18 ...), course, instructor (with enrolled count), room | OK. Caveat: current term only, so take a snapshot every term |
| S10 | `GET /buis/General/CourseFinalProgram.aspx?p=ex` | E and excuse (mazeret) exam schedule | OK |
| S11 | `GET /backend/api/bolumler` | 344 programs as JSON: `kod, bolum (TR), ingilizceAdi, statu (LISANS/MASTER/PHD/YANDAL/...), fakulte` | OK |
| S12 | `bogazici.edu.tr/en/pages/lisans-programlari/{id}` (49 pages, index at `/en/pages/undergraduate-catalogue/213`) | Undergraduate Catalogue: department curricula by semester, course descriptions with hours `(3+2+0)`, Turkish course names, catalog prerequisite text | OK. Caveat: some departments show an old curriculum (the CMPE catalog is pre-2025) |
| S13 | Department sites, e.g. `cmpe.bogazici.edu.tr/undergraduate/curriculum/`, `/people/faculty/` | Current curriculum ("Curriculum 2025" / "Pre-2025"), elective lists, double major and minor, internship, instructor emails | OK. Caveat: about 40 departments, each with different HTML, so each needs its own parser or semi-manual entry |
| S14 | `akademiktakvim.bogazici.edu.tr/tr/events/akademik` plus the yearly PDF (`mediastore…/1582-20262027-….pdf`) | Academic calendar: registration, add/drop, course withdrawal, advisor day, exam periods | OK. `/tr/json` returned an empty list without parameters, so use the HTML and PDF |
| S15 | `summer.bogazici.edu.tr/tr/pages/ders-listesi/12425` plus the calendar and fee pages | Summer school course list (course.section, instructor, department, syllabus PDF), calendar, fees, refunds | OK |
| S16 | `bogazici.edu.tr/tr/pages/ogrenci-yonetmelik-ve-yonergeler/652` | Regulation PDFs: undergraduate education regulation, registration directive, special student, discipline, scholarships, amnesty law guidelines, and others | OK |
| S17 | `ogrenciler.bogazici.edu.tr` | HSS course list PDFs (per term and full), tuition and fees, academic advising, minor and double major pages | OK |
| S18 | `yadyok.bogazici.edu.tr/tr/pages/hazirlik-birimi/2462`, `mlu.bogazici.edu.tr/en/pages/faculty/2736` | Prep school instructors (200+ emails), Modern Languages Unit, YADYOK regulations and policies, program descriptions | OK |
| S19 | `oidb.bogazici.edu.tr` | Classroom list and information, excuse exam application, FAQ, double major / minor / internal transfer procedures | OK |

### Sources that don't work or aren't needed

- The `/BUIS/General/schedule.aspx` form POST is protected by reCAPTCHA v3 ("You could not pass the reCAPTCHA check"). We don't need it, because S2 gives the same `(kisaadi, bolum)` list without a captcha.
- `/guide/index.html` is a Flash page and no longer works.
- `burehber.bogazici.edu.tr` requires a BUSign login to search staff. Visitors only see unit contact details. Instructor emails come from S8, S13, S15 and S18 instead.
- `/scripts/sch_map.asp?BN=…` returned an empty map link. The building can be read from the room code prefix (BM, NH, VB, ETB, ...).

### Ingest notes

- Days and hours: `Days` is a sequence of `M T W Th F St` tokens, and `Hours` is the slot numbers concatenated with no separator. That is ambiguous once slots reach 10: `TTT / 91011` means 9,10,11, and `TTWW / 910910` means 9,10,9,10. In testing, 27 of 312 rows had this form. Split `Hours` into exactly `len(days)` parts, each between 1 and 14. If more than one split works, pick the one where slots on the same day are consecutive.
- Slot times are on the page: Slot 1 is 09:00-09:50, up to Slot 14 at 22:00-22:50.
- LAB and P.S. rows have an empty code. Attach them to the main section above them, and count them in conflict checks.
- Rough volume: one term is about 83 requests to S1, plus one quota request (S5) per section and one prerequisite request (S4) per course. Backfilling S1 for 10+ years is about 83 × 36 terms, or roughly 3k requests. Do the backfill once with a rate limit (say 1 req/s), then refresh at the start of each term and after add/drop.

### Suggested minimal DB schema

`departments(prefix, name_en, name_tr, faculty, statu)` · `courses(code, name, credit, ects, desc, hours_split)` · `sections(term, code, sec, instructor, delivery, final_date, final_slot, required_for, departments)` · `meetings(term, code, sec, kind[LEC/LAB/PS], day, slot, room)` · `quotas(term, code, sec, capacity, dept, statu, quota, consent, open_only_for)` · `class_quotas(...)` · `prereqs(code, group_id, req_code)` · `prereq_conditions(code, gpa, senior, junior, consent_and, consent_or)` · `coreqs` · `curricula(program, version, semester_no, slot_code, slot_type[required/elective-pool])` · `elective_pools(pool, code)` · `syllabi(term, code, sec, url)` · `final_exams(term, date, slot, code, instructor, room)` · `advisors(dept, responsibility, name, phone, room, email)` · `people(name, email, unit, source)` · `calendar_events(term, title, start, end, type)` · `regulations(doc, chunk, embedding)` · `summer_courses(...)`.

## A. The two main questions

### 1. `get_remaining_courses`: "Which courses do I still need to take?"
1. Data: curriculum from S13 (current, department site), with S12 (catalog) as fallback and for students who entered under an older curriculum. Elective pools from the S13 "Elective Courses" pages and the S17 HSS list. Credits and ECTS from S3.
2. Description: The student gives their department, entry year (to pick the curriculum version), and the courses they have taken and passed. The tool lists the required courses still missing and the elective slots still open, e.g. "2× CMPE departmental elective, 1× HSS, 1× Science elective".
3. Logic: Walk the curriculum slots in order. Drop each required course the student has already taken. Assign the student's other courses to elective slots greedily, filling the most restrictive pool first. Return what is left plus the remaining credit and ECTS gap. The output uses the input format of tool 2 (`[{code}|{pool}]`).
   Caveat: curriculum data has to be entered semi-manually per department. Start the MVP with 3-5 departments.

### 2. `plan_semester`: "Which courses can I take this term?"
1. Data: S1 (offered sections and slots), S4 (prerequisites), S5 (quota, consent, department restrictions), output of tool 1.
2. Description: The student gives the courses they want or need (or the output of tool 1), their department, their year, and the maximum number of conflicts they accept. The tool returns section combinations they can actually take this term, ranked, with the conflict count for each.
3. Logic:
   a. Remove courses not offered this term (S1), and say which term they are usually offered in (tool 7).
   b. Remove courses whose prerequisites aren't met (tool 4).
   c. Remove sections whose quota excludes the student's department or year, and flag the ones that need consent.
   d. Backtrack over the sections of the remaining courses. For each combination, count (day, slot) conflicts including LEC, LAB and PS. Use `max_conflicts = min(user value, 2)` as a hard cap, since advisors generally don't approve more than 2.
   e. Fill elective pools with candidate courses.
   f. Return the top N plans, ordered by fewest conflicts, then most courses, then fewest consent requirements, then no final exam clashes.

### 3. `check_schedule_conflicts`
1. Data: S1 `meetings`, plus final date and slot from S9 or S1.
2. Description: For a list of sections (e.g. `CMPE322.01, MATH201.02`), shows class time conflicts and final exam clashes.
3. Logic: Group all meetings by `(day, slot)` and report every cell with two or more entries, naming the courses and the number of hours. For finals, match on `(date, slot)`. Check that total conflicts are at most 2.

### 4. `check_prerequisites`
1. Data: S4 (structured), cross-checked against the "Prerequisite:" text in the S12 catalog.
2. Description: Explains the prerequisites, corequisites and "GPA / senior / junior / consent" conditions for a course, and compares them with the courses the student has taken to say whether they are met.
3. Logic: Turn the prerequisite groups into a boolean expression (OR within a group, AND between groups; to be verified). Evaluate it against the student's courses and list what is missing. Mark corequisites as "must be taken in the same term".

## B. Course information

### 5. `search_courses`
1. Data: S1 (all terms), S3.
2. Description: Searches courses by code, name, instructor, department, day and time range, credits or ECTS, and delivery method (in person or online). Handles filters like "only courses that leave Friday free".
3. Logic: SQL filters on `sections ⨝ meetings`. For free text on names and instructors, use LIKE or FTS on Turkish-normalized strings.

### 6. `get_course_details`
1. Data: S1, S3, S5, S6/S7, S12.
2. Description: For one course: sections, instructors, days and times, rooms, credits and ECTS, weekly hour split (3+2+0), description, final exam date and slot, which departments require it ("Required for Dept."), and the syllabus link.
3. Logic: Join the relevant tables. If no term is given, use the latest one.

### 7. `get_course_offering_history`: "Which terms is this course offered in?"
1. Data: S1, every term from 2014/2015 to now.
2. Description: Shows which terms the course was offered in, with how many sections and which instructors, and predicts a pattern such as "fall only", "every term" or "every other year".
3. Logic: `GROUP BY term` on `sections`. Count fall, spring and summer offerings over the last 6 years and apply simple rules to make the prediction.

### 8. `get_course_quota`
1. Data: S5, without `Current`.
2. Description: Max. classroom capacity, departmental quotas, class-year quotas, any "open only for these departments" restriction, and consent status. For example, CMPE362.01 has capacity 42 and ALL/ALL Consent Of Instructor.
3. Logic: Parse the rows. Set `consent_required=true` when `quota == "Consent Of Instructor"`, and null when the quota is "Unlimited". If the student's department, status and year are given, also return whether they can register for the section.

### 9. `get_syllabus`
1. Data: S7 (per term), S15 (summer school PDFs).
2. Description: Lists and summarizes current and past syllabus PDFs for a course: grading weights, books, weekly topics.
3. Logic: During ingest, try the URL for each `(term, code, sec)`. On a 200, download the PDF, extract the text, and store it. If the requested term has no syllabus, return the closest earlier one.

### 10. `get_ects_catalog`
1. Data: S3.
2. Description: Lists every course for a prefix, including ones not currently offered, with credits and ECTS. Answers questions like "which electives have the most ECTS".
3. Logic: A direct table query.

### 11. `get_course_description`
1. Data: S12 catalog.
2. Description: The official course description, the Turkish course name, and weekly lecture/lab/PS hours.
3. Logic: Extract course blocks from the catalog text with a regex on `PREFIX NUM Name (x+y+z) cr ECTS e`.

### 12. `get_elective_options`
1. Data: S13 elective pages, S17 HSS PDFs, S1 (whether it's offered this term).
2. Description: For an elective pool (HSS, departmental, complementary, science, ...), returns the courses offered this term with days, times and quota.
3. Logic: `elective_pools ⨝ sections(term)`. Optionally keep only courses that don't conflict with the student's current schedule (tool 3).

## C. People

### 13. `get_instructor_info`
1. Data: S1 for instructor names and their sections across all terms. Emails from S8, S13 faculty pages, S15 and S18.
2. Description: The courses an instructor teaches this term and has taught before, plus their email and office if known.
3. Logic: Normalize the upper-case names from S1 for Turkish characters and match them against the `people` table after stripping titles. Caveat: name matching is fuzzy. If no email is found, point the user to the department page.

### 14. `get_advisors`
1. Data: S8.
2. Description: Gives the student's advisor based on department and semester (e.g. "5-6 Dönem" maps to one person), with phone, room and email. Includes minor, prep, master's and exchange advisors.
3. Logic: Convert the department name to its Turkish name with S11. Parse the `responsibility` field in S8 (`"3-4 Dönem"`, `"7-40 Dönem + EXCHANGE"`) as a range and match it against the student's semester.

### 15. `get_prep_school_instructors`
1. Data: S18 (Preparatory Unit, Modern Languages, Advanced English), and S1 with `kisaadi=YADYOK` for AE, ENG and language sections and their instructors.
2. Description: Lists prep school instructors with their emails, and Modern Languages instructors (German, Japanese, ...) with the sections they teach.
3. Logic: Scrape names and emails from the pages, then match names against the YADYOK instructors in S1.

### 16. `find_contact`
1. Data: the `people` table (S8, S13, S15, S18) plus unit contacts from S19 and S17.
2. Description: Answers questions like "who do I write to at ÖİDB about an excuse exam" or "who is the CMPE department secretary".
3. Logic: FTS on name and unit. Caveat: BURehber requires login, so coverage is limited to what public pages list.

## D. Exams

### 17. `get_final_exam`
1. Data: S9 (includes room, current term), S1 (Exam date and Sl. slot, including past terms).
2. Description: A course's final exam date, time range and room.
3. Logic: Use the S9 record first, then fall back to `final_date/final_slot` from S1. Map the slot to a time range using the S9 headings (SLOT 1 is 09:00-12:00, and so on).

### 18. `get_my_exam_calendar`
1. Data: S9, S1.
2. Description: A chronological final exam calendar for the student's courses. It shows clashes in the same slot and days with three exams. Can also export .ics.
3. Logic: Join the courses with the finals, sort by date, and check `(date, slot)` clashes and the count per day.

### 19. `get_excuse_exams`
1. Data: S10, plus S19 (the excuse exam application page) for the procedure.
2. Description: The E and excuse exam schedule and how to apply.
3. Logic: The S10 table plus static procedure text.

## E. Rooms (derived)

### 20. `get_room_schedule`
1. Data: derived from S1 `meetings.room`; capacity from S5 or S19.
2. Description: The weekly occupancy grid for a room, e.g. "BM A2".
3. Logic: `meetings WHERE room = ?` laid out as a day × slot grid.

### 21. `find_empty_room`
1. Data: derived from S1.
2. Description: Answers "which building has a free classroom on Tuesday at 14:00?", useful for finding a place to study.
3. Logic: All known rooms minus the rooms used in that `(day, slot)`, filtered by building prefix. Caveat: this only reflects the class schedule. Events and reservations are unknown.

## F. Calendar, regulations, programs

### 22. `get_academic_calendar`
1. Data: S14 (HTML event list and yearly PDF).
2. Description: Registration, add/drop, course withdrawal, advisor approval days, the finals period and holidays. Answers questions like "when is the last day to withdraw from a course?"
3. Logic: Store events as `(title, start, end, type)`. Filter by date or keyword, or return the next X events after today.

### 23. `search_regulations`
1. Data: S16 PDFs (the undergraduate education regulation and others), S18 YADYOK regulations, S13 department rules.
2. Description: Answers regulation questions: maximum course load, honor and high honor, probation, repeating courses, course withdrawal, graduation requirements, prep school exemption.
3. Logic: PDF to text, split into chunks by article, then embeddings or FTS. Return the article number and PDF link with each answer.

### 24. `get_double_major_minor_info`
1. Data: double major and minor pages from S17 and S16, department double major and minor pages from S13, minor advisors from S8.
2. Description: Which departments a student can do a double major or minor with, the requirements (GPA), the extra courses, and the advisor.
3. Logic: One structured record per program. If needed, reuse tool 1's logic to answer "which courses do I still need for the double major".

### 25. `get_summer_school`
1. Data: S15 (course list, syllabi, calendar, fees, refunds), S1 with `donem=…-3`.
2. Description: Courses offered in summer, their instructors and syllabi, fees, and the registration calendar. Answers "can I take course X in the summer?"
3. Logic: Query summer term sections and intersect them with tool 1's output to show which remaining courses the student could finish in summer school.

### 26. `get_tuition_fees`
1. Data: tuition and fees from S17, summer fees from S15.
2. Description: Tuition and fee amounts and payment deadlines.
3. Logic: A snapshot of the static pages. The date fields link to tool 22.

### 27. `list_programs`
1. Data: S11, S2.
2. Description: All undergraduate, graduate, minor and certificate programs, with their faculties and course prefixes.
3. Logic: A direct query. Other tools use it to resolve names between Turkish, English and prefix.

## G. Derived helpers

### 28. `calculate_gpa`
1. Data: user input (courses and grades), credits from S3, grade coefficients from S16.
2. Description: Term and cumulative GPA, the term average needed to reach a target GPA, and the distance to the honor, high honor and probation thresholds.
3. Logic: Credit-weighted average. The thresholds are constants taken from the regulation.

### 29. `check_course_load`
1. Data: S1 (credits and ECTS), S16 (course load limits).
2. Description: Whether the planned credit and ECTS total is within the allowed load, and the GPA needed for an overload.
3. Logic: Compare the total credits with the regulation's rule, which depends on GPA and year.

### 30. `find_alternative_sections`
1. Data: S1, S5.
2. Description: Answers "CMPE150.02 is full or clashes, is there another section?" by listing the other sections of the same course with their conflict count against the current schedule and their quota restrictions.
3. Logic: Other sections with the same code, checked with tool 3 for conflicts and tool 8 for eligibility.

### 31. `get_graduation_status`
1. Data: tool 1, tool 28, graduation requirements from S16.
2. Description: Remaining credits and ECTS, required courses, electives and the GPA requirement, plus an estimate of the earliest term the student can graduate.
3. Logic: Place the remaining courses from tool 1 into terms using tool 7's offering predictions and the prerequisite chain (topological sort).

## Suggested MVP order

1. Ingest S2, then S1 (last ~6 terms), then S5 and S4. Build tools 5, 6, 7, 8, 3 and 4.
2. Enter the curricula for 2-3 departments (S13). Build tools 1 and 2.
3. Ingest S9, S8 and S18. Build tools 14, 15, 17 and 18.
4. Ingest S14 and S16 (RAG). Build tools 22 and 23. Everything else comes after.
