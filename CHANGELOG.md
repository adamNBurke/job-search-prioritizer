# Changelog

This file lists what changed in each release of job-search-prioritizer, newest first.

## 1.2.0 - 2026-12-10

A directory of 975 employers, a scan that stops at a stated limit, tiers sized for a person to read, and commands that answer in under two seconds. A data folder made by 1.1.0 works as it is, with every status kept.

### Added

- A larger starter directory. It grew from 119 to 975 employers (307 on Greenhouse, 136 on Lever and 532 on Ashby). Each carries an industry, a size and a stage where a source supports one, and the field is left empty where none does.
- A limit on every scan. A scan reads at most 150 boards from each job-board host and starts no new board on a host after 150 seconds. It reads first the boards you named and the boards that hold a role in tier A or B or a role you saved or applied to. A board answered from the saved copy does not count toward the 150, and the boards past either limit wait for the next scan with their last-read roles kept.
- Your last list while you wait. A later scan opens the board of your last scan first, so you have a list to read while it scans. When it ends, it tells you that the board now shows the new scan and that an open page needs a reload, or gives you the path when the board could not be opened.

### Changed

- What "new" means. A role is new when no earlier scan has shown it to you, however recent that scan was. In 1.1.0 new was counted by day, so a second scan on the same day still called new every role found that day. Now a second scan of the day marks only what the first did not show, and says so in the funnel file and on the board: "5 new since your earlier scan on 2026-12-09." or "Nothing new since your earlier scan on 2026-12-09." When it finds nothing new, the board is not opened again. A posting you pasted in on that day counts as shown. A first scan and a scan on a later day read as they did in 1.1.0.
- Tiers sized for a person. Tier A holds at most 25 jobs and tier B at most 75, and a job posted in several places takes one place. When more than 100 jobs wait to be read, the tool offers new cutoffs before any is read.
- Each job is read once. Claude reads every tier A and B job before the list is shown, reads no tier C job, and does not read again a job it read on an earlier scan.
- Chat shows the best 25 roles and says where the rest are.
- Faster commands. The five commands that score jobs (`calibrate`, `criteria-test`, `function-review`, `rank` and `track`) took about 7.0 seconds on a folder of 96 jobs and now take under 2.0, with the same output byte for byte. The other fifteen commands that need no network finish in under 0.2 seconds.
- One more try for a failed request. A job board request that fails to connect is tried once more after the usual wait of one second, so one slow connection no longer loses that board for the whole scan.
- What a scan costs, measured on 2026-12-09 on Casey, the demo's fictional job seeker. A first scan read 224 of 936 job boards in 2m 32s and then took $1.44, 18 requests and 2m 31s of API time. A second scan read 230 boards in 2m 32s and then took $1.05, 13 requests and 1m 31s of API time. A scan reads job boards for longer than in 1.1.0, because it reads more than 220 boards where 1.1.0 read 119. The README sets these figures beside those of 1.1.0.
- For maintainers: two review passes removed 878 and 141 lines of Python and 103 tests that another test covers (88 and 15). With the fixes of this release included, the code is 680 lines shorter than before the passes (46,440 to 45,760). Command output was compared before and after each pass and did not change.

### Fixed

- Setting a status on a role whose entry in a hand-edited ranked file has no tier no longer ends with an internal error, and the status is kept. A tier in that file that is not A, B or C is recorded as none.
- Marking a role from a damaged ranked file that lacks its criteria version now says the file is damaged, where it showed an internal error.
- A criteria file that holds a very large whole number is now checked without a crash.
- A posting date that is set but is not a real calendar day, such as 2026-02-30, now reads "posting date not readable", where it read "posting date not published".
- A postings file edited by hand with a whole-number pay figure too large to compute with now gets a plain sentence, where the command ended with an internal error.
- A reason template you edited by hand that has no final period now reads the same in the Markdown, the JSON and the CSV. Before, the JSON and the CSV added a period and the Markdown did not.
- A resume file whose name or folder holds a control character, a line separator or an invisible formatting character, such as one that reverses the reading direction, is now counted as unusable, where it was listed as usable.
- The start skill now says never to suggest a figure for your pay floor, not even as an example.
- The start skill now tells Claude to keep a skill taken from your resume in the resume's own words.
- The install steps in the README now say what you will see: the scope list that `/plugin install` opens, the trust prompt, and that Claude Code is not found in a new terminal window until the PATH lines are typed.

### Limits

- The read that hides jobs from another kind of work is not steady from one run to the next. On 86 jobs of a fresh scan, two runs of the start skill hid 9 and 15, and two runs of the scan skill hid 9 and 2. A hidden job is counted in the funnel file and can be brought back.
- The search for your resume does not list a file whose name or folder holds a zero-width joiner or non-joiner, which words in Persian, Urdu and several Indic scripts use. Give the path of such a file yourself.

## 1.1.0 - 2026-12-04

A results board for your A and B roles, reruns that lead with what is new, and a tracker for the roles you apply to.

### Added

- A results board. Every scan and rank writes `board.html` in your data folder, a page of your tier A and B roles, each with its reason first and a link to apply. It needs no network and no script, and it opens from disk.
- Reruns that lead with the new roles. A role is new when it first appeared since your earlier scan. The board lists new roles first in each tier and marks them "New", and `ranked/funnel-<date>.md` opens with the new tier A and B roles. When something is new, the scan skill opens the board in your browser.
- Opening the board again without a scan: ask Claude to open your board.
- A tracker on the board. Give a role a status (saved, applied, interviewing, rejected or archived) by telling Claude, for example "I applied to the Operations Manager role at Acme", and the new track skill records it with the date. The board shows each role with a status as a card in a lane beside the list, and each lane folds, with the Rejected lane folded when the page opens. A status follows the job: when one posting closes while another with the same company and title is still open, the status moves to the open one, whose card says the other posting closed, and a saved role is archived for you only when its last posting closes, then put back in Saved if a posting of it opens again.
- Reposts and roles posted in several places. A role that comes back under a new posting id is linked to the earlier one, carries its status and is no longer called new. The same company and title posted at different places is one entry that says "Posted in 2 locations" and lists each place once, with a semicolon between places, counting places that are the same, such as "USA" and "Remote - US", as one.
- One icon to switch the board between the light and dark theme, in place of two.
- The points each line added, in a role's detail on the board. For every role they add up to the score the ranked list prints.
- For maintainers: `tools/clean_room.py` opens a shell on macOS with an empty home folder and only the system folders on its PATH, for trying the install the way a new user would.

### Changed

- The reason lines are reworded in the ranked list, the funnel and the board, so they say the fact and no longer repeat what you asked for. For example, "Remote, which fits what you want." is now "Remote.", "Posted: Posted 7 days ago." is now "Posted: 7 days ago.", and a role with no stated date says "Posted: not stated."
- A letter sentence joined from two things you said now counts each join as one changed word, toward the 20% of the body that may be other than your own words. Whole sentences in any order, and words cut from one of your sentences, still cost nothing. `check.md` lists every joined sentence so you can read it before you send the letter.
- The letter check treats "nothing", "neither", "nor" and "none" as negative words, as it treats "not" and "never": keeping the part of your sentence after one of them, without it, counts as changed words, and a typo fix may not change one.
- For maintainers: the leak check pins a sha256 for each picture it allows in `tools/leak_policy.json` and fails when a picture no longer matches.

### Fixed

- A draft with only a greeting and a sign-off, or with no words at all, is no longer saved as a letter. The check says there is no body and saves nothing.
- The letter check can no longer run for a long time on answers or samples that repeat the same words many times. It finishes, or stops with a sentence that names the draft.

## 1.0.2 - 2026-12-01

Five more fixes from the same review of the 1.0.0 code.

### Fixed

- A typo fix in a letter can no longer change a number or a negative word. Before, a fix such as "now" to "not" or "2019" to "2018" counted as your own words. Make that kind of change in the draft, where the check counts it.
- Only a short greeting and sign-off are left out of a letter's word count: the first 2 lines under the greeting and the first 5 under the sign-off. Before, any number of short lines there went uncounted.
- A job title in a posting can no longer add headings or links to the title view file, `titles/proposal-view.md`. Titles, family names, terms and skill names are now written there as plain text.
- The letter check no longer counts your own words as changed because an earlier part of the same sentence holds a negative word. If your answer was "I have never missed a deadline and I led the whole team to a launch", the draft line "I led the whole team to a launch" now counts as yours. This applies when the part you keep starts with I, we, my or our after a comma, a dash or a joining word such as "and" or "but".
- A criteria file in which a family's `terms` is not a list now gets a plain error message. Before, the command stopped with an internal error.

## 1.0.1 - 2026-12-01

Four fixes from a review of the 1.0.0 code.

### Fixed

- A scan no longer stops when one posting holds a broken character, such as half of an emoji. The character is replaced and the scan goes on.
- A requirement such as "10+ years of experience building our platform" is now read as a years ask. Before, the word "our" made the tool skip it, so a role asking for far more experience than you have could reach tier A.
- Starting a letter again for the same role no longer writes over your earlier answers and draft. The letter skill reads them first and asks whether to continue or start over.
- The maintainer tool `tools/export_public.py --into` now refuses a folder that is not a clone of this repository.

## 1.0.0 - 2026-11-24

The first release.

### Added

- A start skill that sets up your data folder, takes your resume as a PDF, a Word document or a Markdown file, and walks you through a short interview about the work you want: level, years of experience, pay floor, remote and location preferences, work authorization, industries wanted and ruled out, company size, deal-breakers, and how much each of those matters to you. Run it again at any time to retune your answers, and your earlier settings are kept.
- Title discovery. The tool pulls the skills out of your resume, samples real postings from public job boards, and shows you which job titles ask for those skills as counts, including titles you did not list. You approve, reject or edit each one.
- Scanning of the public job boards that companies host on Greenhouse, Lever and Ashby, starting from a shipped directory of companies filtered by your industries and company size. Requests are paced and cached, and the same inputs give the same results within the cache window.
- Your own target companies, which the tool resolves to their job boards or tells you it could not, and pasted postings, either as text or as a link, scored like any scanned role.
- Hard filters and weighted scores read from settings you can open and edit. A role that fails a filter says which one. A criterion with no data in a posting is shown as a gap and left out of the score instead of counting as zero. Scoring is plain code, so the same inputs always give the same tiers.
- A ranked list in A, B and C tiers, with the plain-English reason first, the gaps, and a link to apply for each role. Roles that are no longer listed on a re-scan are marked closed and drop out. Duplicate postings appear once.
- A review skill that walks through your top roles and lets you mark each recommendation right or wrong with a note of your own. Each mark records which version of your settings produced the ranking.
- A scan skill for later sessions: re-scan the boards, add companies, paste a posting the tool missed, and see the re-ranked list.
- A letter skill that builds a cover letter for a ranked role mostly from your own words. You answer a few pointed questions or share your own writing, the tool tightens your answers, and the saved letter must be at least 80% your own words, counted in runs of three or more words. A tone check names any line that sounds machine-written, such as an em dash, a stock phrase or a setup sentence ending in a colon. The letter is saved as Markdown beside the role it was written for.
- A Send to career-ops block at the end of every ranked list, with your tier A roles in the shape the career-ops plugin reads for its pipeline, so the two tools can work side by side.
- Saved summaries of your interview, your title choices and each scan, as plain files you can read and quote.
- A once-a-day check for a newer release. It sends nothing about you, shows one line when a newer version exists, and can be turned off.
- A feedback skill that drafts a bug report, a feature idea, a win or a note from what you tell it, with personal details stripped. You review it and send it yourself. After your first ranked list the tool also shows a one-time invite to share a win in the Wins category of GitHub Discussions.
- A full demo run for a fictional job seeker named Casey in `demo/casey-ops/`, with the interview answers, the title counts, a ranked list, a cover letter and screenshots. A test rebuilds the demo from fixtures, so it cannot drift from the code.
- Support on macOS, Windows and Linux with only Claude Code, git and uv installed. Continuous integration runs the tests and the skills in real shells on all three systems, and plugin validation on Linux, on every push.
- A leak check that runs before every commit and in continuous integration, so personal data and any LinkedIn access code cannot reach the repository.
- Bug and feature issue forms, a Wins discussion form, a support page, a contributing guide, a pull request template, a security policy, a code of conduct and a guide for agents.

### Privacy and limits

- Your data lives in a folder you choose, outside the plugin, and the plugin never writes your data into its own folders.
- The tool never submits an application, sends no telemetry, and makes no requests to LinkedIn. The only network requests go to public job boards, to a posting link you paste, and to the once-a-day release check.
