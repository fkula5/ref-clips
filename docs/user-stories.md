# ref-clips: user stories (current behaviour)

ref-clips is a web app where basketball referees and coaches upload match recordings, cut clips from them, describe and rate each decision, share clips, and review referees' work in training groups and sets. This catalogue describes what the app does today, for the whole app. The code is the source of truth: where an older document disagrees, this file follows the code.

Scope: every screen reachable from the Vue interface, plus the public pages that need no login. Features that exist in code but are switched off in the MVP (clip boundary editing, ZIP export of clips) are listed under "Not covered / unclear", not as stories.

## Roles

A user may hold several roles. Administrator is a role of the whole application; coach and referee are held in a workspace and apply to that workspace's content only. An action on a match, clip or other object takes the roles from the object's workspace, an action without one (adding a match, opening a list, the menu) from the current workspace. A workspace's coordinator counts as a coach there and also appoints its coaches (section 19). The interface calls a workspace „Organizacja”. A role grants a right only where the story says so; the admin role alone does not give rating or sheet rights.

| Role | Polish label | Who | Main rights |
|---|---|---|---|
| Referee | „sędzia” | An account with the referee role | Adds matches they referee, uploads and describes their recordings and clips, fills in self-assessments, sees own profile |
| Coach | „szkoleniowiec” | An account with the coach role | Rates clips, fills in assessment sheets, runs training groups and sets, adds clips without a match |
| Admin | „administrator” | An account with the admin role | Manages accounts and roles, retention and disk, activity and audit log, the shared dictionaries, archives workspaces; may delete any match, recording, clip, rating, comment or sheet (see the stories for the exact rules) |
| Visitor | — | Anyone with a public link, no account | Opens a shared clip or recording at `/s/…`; with an invite link can create an account (WS-04); cannot see anything else |

Terms used in the stories:

- **Crew**: the three match slots CC, U1 and U2. A crew member counts for permissions only when the slot is linked to an account. A typed name in a slot does not.
- **Working copy** (also „wersja robocza”): the 720p MP4 made from an uploaded recording. The original file is removed after a successful conversion.
- **Quarter markers** (also „początki kwart”): the moments where Q1–Q4 or overtime start. Clip quarter and time come from them.

## 1. Sign-in and account

### ACC-01 Sign in with e-mail and password
As a referee, coach or admin, I sign in with my e-mail and password, so that I can use the app.

- The login page has „Adres e-mail” and „Hasło” and the button „Zaloguj się”. Empty fields show „Podaj adres e-mail” or „Podaj hasło”.
- A wrong e-mail or password, or an inactive account, shows „Nieprawidłowy e-mail lub hasło.” Both cases give the same answer.
- After 5 failed attempts for the same e-mail or from the same address within 15 minutes, further attempts are refused with „Zbyt wiele nieudanych prób logowania. Spróbuj ponownie za 15 minut.” A successful sign-in clears the failure count of that account.
- After signing in, the user returns to the page they asked for. A signed-in user who opens the login page is sent to „Mecze”.

### ACC-02 Stay signed in
As a signed-in user, I stay signed in while I work, so that I am not asked for my password all the time.

- A session lasts 30 days. Activity extends it to 30 days from that moment, at most once a day.
- When the session has expired, the app shows the login page and remembers the page to return to.
- A form sent from a page that is out of date is refused with „Nieprawidłowy token CSRF — odśwież stronę i spróbuj ponownie”.
- A session ends when the account is deactivated, when a new password is set through a link, or on logout.

### ACC-03 Set a password from a link
As a user who got a link from an admin or from a reset e-mail, I choose my password, so that I can sign in.

- The page „Ustaw hasło” shows the account's name, e-mail and purpose („aktywacja konta” or „reset hasła”).
- Fields „Nowe hasło” and „Powtórz hasło”. The password has 10 to 256 characters and both fields must match. Button „Zapisz hasło”.
- On success the user lands on the login page with „Hasło zapisane. Możesz się zalogować.”. All existing sessions of the account end.
- A link that is unknown, already used, expired or replaced by a newer one shows „Link jest nieprawidłowy lub wygasł.”. After 20 such attempts from one address within 15 minutes, the page refuses with „Zbyt wiele prób z nieprawidłowymi linkami. Spróbuj ponownie za 15 minut.”.

### ACC-04 Reset a forgotten password
As a user who forgot the password, I ask for a reset link by e-mail, so that I can get back into my account.

- „Nie pamiętasz hasła?” on the login page opens „Odzyskaj hasło”. Field „Adres e-mail”, button „Wyślij link”.
- The answer is the same whether or not an account exists: „Jeśli konto o podanym adresie istnieje, link do ustawienia hasła został wysłany. Jest ważny przez 60 minut.”. A malformed address gets „Podaj poprawny adres e-mail.”.
- A mail is sent only to an active account, at most once every 5 minutes and 3 times per hour per address. One address may make 5 requests per 15 minutes; more get a „Zbyt wiele próśb o reset hasła…” message. The whole app sends at most 50 reset mails per hour.
- The reset link is valid for 60 minutes and then works as in ACC-03.
- No mail is sent when the server has no mail configured; the visitor still sees the same answer.

### ACC-05 Log out
As a signed-in user, I log out, so that nobody else can use my session on a shared computer.

- „Wyloguj się” is in the sidebar and in the mobile navigation.
- Logging out ends the session and returns the user to the login page.

### ACC-06 Public pages need no login
As a visitor without an account, I can open only the pages that do not need one, so that the rest of the app stays closed to me.

- Public pages: sign-in, password reset, set-password link, public share links (`/s/…`), e-mail unsubscribe, invite link (`/join/…`), account confirmation link (`/register/…`), and the connection-error page.
- Any other address sends a signed-out visitor to the login page.
- A set-password link shows the name and e-mail of its account (see ACC-03). A share link shows no account data. An invite link shows the name of its workspace only; a confirmation link shows the e-mail address it was sent to and the workspace name.

## 2. Matches

### MAT-01 Browse the match list
As any signed-in user, I browse matches, so that I find the one I need and see where its work stands.

- „Mecze” lists matches 25 per page, with date, teams, league, crew, the number of clips and of undescribed clips, and a protocol marker when a scoresheet is attached.
- Each match shows one state: „brak nagrania”, „wgrywanie”, „konwersja” (with „w toku” or the queue position), „błąd konwersji”, „brak znaczników kwart”, „gotowy” or „pełne nagranie usunięte”.
- When no match fits the filters, the page shows „Brak meczów dla wybranych filtrów”.

### MAT-02 Filter the match list
As any signed-in user, I filter matches, so that I can narrow the list down.

- Filters: „Data od”, „Data do”, „Liga”, „Sędzia”, „Grupa” and „Tylko moje”. Buttons „Filtruj” and „Wyczyść”.
- „Tylko moje” shows matches I created and matches where I am in the crew.
- All filters combine.

### MAT-03 Add a match
As an admin, coach or referee, I add a match with its date, league, teams, kit colours and crew, so that recordings, clips and documents can be attached to it.

- „Dodaj mecz” is shown only to admins, coaches and referees.
- Date is required and must be a real date. The new-match form suggests today's date in the local timezone.
- League is chosen from the active league list. Team names take up to 100 characters; kit colours up to 50, defaulting to „białe” (team A) and „ciemne” (team B).
- Crew: CC and U1 must be filled; U2 may be left empty. Each slot is either an active referee account picked from a list, or a typed name for someone without an account. A missing CC or U1 gives „Uzupełnij obsadę: brakuje pozycji …”.

### MAT-04 Referee saves only their own match
As a referee, I can save a match only when my account is in one of its crew slots, so that I do not add matches I did not referee.

- Saving a match whose crew has no slot with the referee's account is refused with „Jako sędzia możesz zapisać tylko mecz, w którego obsadzie jesteś — wybierz swoje konto na jednej z pozycji.”.
- A new match opened by a referee has CC pre-filled with the referee's own account.
- Coaches and admins can save any crew.

### MAT-05 Edit a match
As an admin, or as the coach or referee who created the match, I change its details and crew, so that the record stays correct.

- An admin can edit any match. A coach or referee can edit only matches they created.
- The same rules as in MAT-03 apply to the values.
- Other users see the match but not the „Edytuj” action.

### MAT-06 Delete a match
As an admin, or as the creator of a match that has no published sheet and no submitted self-assessment, I delete the match, so that a mistake can be removed.

- The confirmation „Usunąć mecz?” warns: „Usunięcie meczu oraz jego nagrań, klipów i opinii jest trwałe.”.
- Deleting removes the recordings and their files, the clips, ratings, comments and scoresheet files of the match.
- A creator who is a coach or referee cannot delete a match with a published sheet or a submitted self-assessment; only an admin can.

### MAT-07 Open a match
As any signed-in user, I open a match and see its recordings, clips, documents and comments, so that I have the whole picture in one place.

- The header shows both teams with their kit colours, date, league, crew, who created the match and when, and the match state.
- Sections: „Obsada sędziowska”, „Nagrania”, „Klipy”, „Arkusze oceny”, „Samooceny”, „Protokół” and the comments (see RAT-05).
- Document lists show only what the viewer may see (see SHT-04 and SAM-06).

## 3. Match scoresheet (Protokół)

### PRO-01 Attach scoresheet files
As a crew referee, a coach or an admin, I attach scans or photos of the match scoresheet, so that they are kept with the match.

- Accepted types: PDF, JPEG, PNG, WebP and HEIC/HEIF. The type is read from the file content, not from its name. Anything else, SVG included, is refused with „niedozwolony typ pliku”.
- A match holds up to 10 files, each up to 20 MB. An empty file is refused.
- The batch is all or nothing: if one file fails, none is saved, and the message names the file.
- A referee may upload only when their account is in the crew. A coach and an admin may upload to any match. Other referees and visitors cannot upload.

### PRO-02 View and download a scoresheet
As any signed-in user, I open or download a scoresheet, so that I can read it.

- Viewing opens the file in the browser; downloading saves it under its original name.
- Files are never reachable from a public share link.
- If the file is missing from the server, the page says „Plik protokołu nie jest już dostępny”.

### PRO-03 Delete a scoresheet file
As a user who may upload to the match, I delete a wrong scoresheet file, so that only correct files remain.

- Deleting asks for confirmation („Usunąć załącznik protokołu?”).
- Only the crew referee (with a linked account), a coach or an admin can delete.

### PRO-04 HEIC files are download-only
As a user opening a match with an iPhone photo of the scoresheet, I can download the HEIC file, so that I can open it on my device.

- HEIC and HEIF files are offered as a download, not shown inline in the page.
- Other accepted types are shown inline.

## 4. Recordings and upload

### REC-01 Upload a recording to a match
As a crew referee, a coach or an admin, I upload a match recording, so that I can mark and cut clips from it.

- The upload button „Prześlij nagranie” and file field „Pliki wideo” accept video files: MKV, MOV, MP4, AVI, TS and any video type.
- A file may be up to 8 GB by default (the server may set a different limit).
- Files travel in 50 MB chunks and an interrupted upload can be resumed from where it stopped.
- Who may upload is the same as in PRO-01: crew referees with a linked account, coaches and admins.

### REC-02 Say what the file contains
As an uploader, I say which quarters the file contains, so that clips get the right quarter.

- „Kwarty w pliku” offers Q1, Q2, Q3, Q4, OT1, OT2 and OT3. Leaving them empty means the file holds the whole match.
- An optional label „Etykieta (opcjonalnie)” describes the file (up to 100 characters).
- „Notatki do znaczników (opcjonalnie)” takes the same notes as PLY-05. When the upload ends, each readable line with a time becomes an undescribed clip; the cuts wait for the conversion.

### REC-03 Upload limits and disk space
As an uploader, I am told at once when the server cannot take my file, so that I can plan the upload.

- Before the transfer starts, a file over the size limit is refused with „Plik jest za duży (maksymalnie 8 GB)”.
- When the server has no room, the upload is refused with „Brak miejsca na serwerze, spróbuj później.” and the refusal is logged for admins (see ADM-09).
- An unfinished upload silent for 60 minutes stops holding disk space; it can still be resumed for 24 hours. After 24 hours of silence it is deleted and the page says „Wgrywanie wygasło (brak aktywności przez 24 h) — zacznij od nowa”.

### REC-04 Cancel an unfinished upload
As an uploader, I cancel an upload that is not finished, so that its space is freed.

- „Anuluj przesyłanie” asks „Anulować przesyłanie?” and warns that the transferred part is deleted.
- A finished upload cannot be cancelled this way; the server answers that the upload is already complete.

### REC-05 Follow the conversion
As an uploader or a crew member, I see whether a recording is ready to watch, so that I know when to start.

- The recording shows one status: „wgrywanie”, „w kolejce do konwersji”, „konwersja” (with a percentage), „gotowe” or „błąd”.
- After a successful conversion, the working copy is ready and the original is removed.
- After an error, „Ponów” starts the conversion again, but only while the original is still on the server. Otherwise the page says „Oryginał został już usunięty — ponowna konwersja jest niemożliwa. Wgraj plik jeszcze raz.”.
- A conversion whose result length differs from the original by more than the larger of 2 seconds and 1 % is treated as failed.

### REC-06 Edit a recording
As a user who may upload to the match, I change a recording's label and the quarters it contains, so that the record matches the file.

- The edit form offers the same choices as REC-02.
- If the new quarters conflict with existing quarter markers or clips, the server first lists the warnings and saves only after the user confirms.
- Once the full recording has been removed, only the label can change; the quarters and markers are frozen.

### REC-07 Delete a recording
As an admin, or as the coach or referee who added the recording or created the match, I delete the recording, so that a wrong file is gone.

- The confirmation „Usunąć nagranie?” warns: „Klipy wycięte z tego nagrania zostaną usunięte.”.
- Deleting removes the working copy, the original if still present, and the clips cut from it.

### REC-08 Play and download the working copy
As a signed-in user, I play a recording; as a crew member, coach or admin, I also download it, so that I can review the match.

- Anyone signed in can play a recording whose working copy is ready.
- Downloading is limited to crew referees with a linked account, coaches and admins. The download is the 720p working copy, not the original; the page says „Pobierany plik to wersja robocza 720p, nie oryginał.”.
- When the full recording has been removed by the retention rule, the page says „Pełne nagranie jest obecnie niedostępne.” and the clips stay.

## 5. Player, markers and notes

The recording page („Analiza nagrania”) combines the player, the quarter markers, the clip markers and the notes box.

### PLY-01 Play and step through the recording
As a crew member, coach or admin, I play, pause, step frame by frame and change the speed, so that I can find the exact moment of a decision.

- The player has play and pause, seeking, „Prędkość odtwarzania” and full screen.
- Keyboard: „Klatka wstecz (,)” and „Klatka naprzód (.)”; „Skróty klawiszowe” lists all shortcuts.
- Other signed-in users can play the recording but do not see the marking controls.

### PLY-02 Set the quarter starts
As a crew member, coach or admin, I set the start of each quarter in the recording, so that clips get their quarter and time.

- Only the quarters declared for the file are offered. „Ustaw tutaj” sets a start at the current moment; „Przestaw” moves it.
- A file declared as a single quarter always keeps its start marker: it can be moved but not removed.
- Quarter markers cannot be changed after the full recording has been removed.

### PLY-03 Mark a decision at the current moment
As a crew member, coach or admin, I mark a decision while watching, so that an undescribed clip is created for it.

- „Wytnij −15 s / +15 s (Z)” creates a clip at the current moment, with a 15-second margin before and after, and queues the cut.
- „Znacznik z notatką (M)” does the same with a short note, e.g. `U1 faul techniczny`; the referee and the category are read from the note.
- A second marker set with (Z) by the same person within one second is ignored.
- „Cofnij znacznik” removes my most recent undescribed marker. If there is none, the server answers „Nie masz nieopisanego znacznika do cofnięcia”.
- Marking is refused while the working copy is not ready, with „Wersja robocza nie jest jeszcze gotowa”.

### PLY-04 Delete a marker
As the author of a marker, or as an admin, I delete a marker, so that a wrong one does not stay in the list.

- „Usuń znacznik” deletes the clip made from the marker, together with its cut file.
- A marker that is already described needs confirmation first.
- A coach or referee can delete only their own markers, and a referee only while they are in the crew; an admin can delete any.

### PLY-05 Create clips from pasted notes
As a crew member, coach or admin, I paste notes such as `2:54 Jan kroki`, so that clips are created in bulk instead of one by one.

- Notes take up to 20,000 characters and 300 lines.
- „Sprawdź notatki” under „Wklej notatki” lists each line with its time, referee, category and any warnings. The values can be corrected before saving.
- Lines whose time is after the end of the recording are skipped and counted.
- „Dodaj zaznaczone klipy” creates one clip for each ticked line. Referee names come from the crew, categories from the category aliases (see ADM-05).

## 6. Clips

### CLP-01 Open a clip
As any signed-in user, I open a clip and see its video, time, category, referee, description, tags, ratings and comments, so that I know what happened and what was said about it.

- The page „Szczegóły klipu” shows the status „nowy”, „w kolejce do cięcia”, „wycięty” or „błąd cięcia”.
- Within a match, „Poprzedni klip” and „Następny klip” step through the clips of that match. Clips without a match have no neighbours.
- A link leads back to the match.

### CLP-02 Watch a clip
As any signed-in user, I watch a clip, so that I can judge the decision.

- A cut clip plays from its file.
- While the clip is still queued, a draft from its start to its end plays from the recording, if the recording is ready.
- When neither is possible, the page says „Plik klipu jest obecnie niedostępny.” or „Podgląd nie jest dostępny.”.

### CLP-03 Download a clip
As any signed-in user, I download a cut clip as an MP4 file, so that I can keep or send it.

- The file name carries the date, league, referee, category and tags of the clip.
- Only cut clips can be downloaded; others answer that the clip has not been cut yet.

### CLP-04 Cut a clip again
As a crew member, coach or admin, I cut a clip again after a failed cut, so that it can be watched.

- „Wytnij ponownie” is offered only after a cut failed and the working copy is still on the server.
- A marker placed after the end of the recording cannot be cut; its message says to delete the marker.
- When the working copy has been removed, the page says „Pełnego nagrania nie ma już na serwerze — klipu nie da się wyciąć ponownie.”.

### CLP-05 Delete a clip
As the author of a clip, or as an admin, I delete a clip, so that a wrong or duplicate clip is removed.

- A coach or referee can delete only clips they added; an admin can delete any.
- Deleting removes the clip's file. The clip also leaves any training set it was in (see the training sets table).

## 7. Clips without a match

### SAC-01 Add a clip without a match
As a referee, coach or admin, I add an already trimmed clip that is not part of a match, so that a decision from a game without a recording is kept.

- „Dodaj klip bez meczu” opens the form „Klip bez meczu”. The file field „Plik wideo” accepts the same formats as recordings.
- A file over 500 MB is refused before the transfer starts. A clip longer than 300 seconds is refused, with the advice to trim the file first.
- Required: league (from the active list), category, and whose call it is (CC, U1, U2 or „cała obsada”). For a single function the referee is required too: an active referee account from the list, or a typed name. The description is optional.
- While the clip is converted, the form shows the progress.

### SAC-02 Correct the header of a clip without a match
As the referee who added the clip, or as a coach or admin, I correct its league, function and referee, so that the clip is labelled correctly.

- Other referees cannot change the header of a clip without a match.

### SAC-03 Describe a clip without a match
As a referee, coach or admin, I describe a clip without a match, so that it can be found and discussed.

- The same description form as in DSC-02 is used.
- A clip without a match has no quarter, so it is never blocked for lack of quarter markers.
- Who may describe: an admin, a coach, and the referee who added the clip or who is named in it.

### SAC-04 Delete a clip without a match
As the author of the clip, or as an admin, I delete it, so that a wrong entry is removed.

- The rule is the same as in CLP-05: a coach cannot delete a clip added by someone else.
- Deleting removes the clip and its files.

## 8. Describing queue

### DSC-01 Work through the describing queue
As a crew member, coach or admin, I open „Opisywanie znaczników” for a match, so that I describe its clips one after another.

- The queue lists the clips of the match that are not yet described, with their time, quarter, author and status.
- A recording can be chosen to limit the queue to its clips.
- When everything is described, the page says „Wszystkie znaczniki są opisane”.

### DSC-02 Describe a clip
As a crew member, coach or admin, I write the category, referee and description of a clip, so that the decision is recorded.

- Referee: CC, U1, U2 or „cały zespół”; a named slot must be a crew slot of the match.
- Category: required and must be active; a clip that already has a category deactivated since may keep it. A category marked as custom needs its own name, up to 100 characters.
- Description: up to 2,000 characters.
- Tags: shown only to users who may tag the clip (coaches and admins: any clip; referees: their own clips). Tags are saved with the description.
- „zapisz i dalej” saves and opens the next clip. „Pomiń i przejdź dalej” moves on without saving.

### DSC-03 Clip blocked until quarters are known
As a referee or coach, I am told why a clip cannot be described yet, so that I know what to fix.

- A clip is blocked, with a message that its quarter is „nieustalona”, when any quarter declared for its recording has no start marker, or when its moment falls before the first marker.
- The page links to the recording so the markers can be set (see PLY-02).
- If the full recording has been removed, the clip can still be described; its quarter comes from the markers that exist.

### DSC-04 Start from the values in the notes
As a referee, I start from values taken from the notes, so that I need only check them.

- A clip created from notes opens with proposed values and the note „Wartości wstępne pochodzą z notatek — sprawdź je i zatwierdź albo popraw.”.

### DSC-05 Keep the first describer
As a crew member, I edit a description later, so that corrections are easy, while the record of who first described the clip stays.

- The first save sets the time and the author of the description. Later edits do not change either.
- Editing a described clip shows „Ten klip jest już opisany. Zmiany zapiszesz jak edycję opisu.”.

### DSC-06 Preview while the cut is queued
As a crew member, I preview a clip while its cut is still queued, so that I can describe it before the file exists.

- While the clip is queued, the form plays the draft from its start to its end, taken from the working copy.
- When the cut is finished, the preview switches to the cut file.

## 9. Ratings and comments

### RAT-01 Rate a clip
As a coach, I give a clip a verdict with an optional comment, so that the referee and colleagues see my opinion.

- Verdicts: „prawidłowa”, „nieprawidłowa” or „dyskusyjna”. A verdict is required; the comment is optional and up to 5,000 characters.
- Each coach has one rating per clip. Saving again changes that rating.
- Admins cannot rate unless they also hold the coach role.
- The crew, the clip's author and earlier commenters are notified of a new rating or of a changed verdict (see NTF-03).

### RAT-02 Edit or delete a rating
As the coach who wrote a rating, or as an admin, I change or delete it, so that it stays accurate.

- A coach edits or deletes only their own rating. An admin can edit or delete any rating.
- When an admin edits a rating, the author stays the coach who wrote it.

### RAT-03 See the ratings of a clip
As any signed-in user, I see every rating of a clip, so that I know what the coaches think.

- Each rating shows the coach's name, the date, the verdict and the comment.
- The clip list shows how many ratings and comments each clip has.

### RAT-04 Comment on a clip
As any signed-in user, I comment on a clip, so that the discussion stays with the decision.

- The comment is required and up to 5,000 characters.
- Comments show oldest first; older ones load in pages of 50.
- The crew, the clip's author and earlier commenters are notified (see NTF-03).

### RAT-05 Comment on a match
As any signed-in user, I comment on a whole match, so that remarks about the game are kept with it.

- The same rules as in RAT-04 apply, with a 5,000-character limit.
- The crew, the creator of the match and earlier commenters are notified.

### RAT-06 Edit or delete a comment
As the author of a comment, or as an admin, I change or delete it, so that mistakes can be fixed.

- An author can edit and delete their own comments. An admin can delete any comment.
- Editing marks the comment as edited only when its text really changed.

## 10. Clip library, filters and downloads

### LIB-01 Browse the clip library
As any signed-in user, I browse all clips in „Klipy”, so that I can find examples across matches.

- The list shows 50 clips per page: the match, time, category, referee, description, rating and comment counts, and a source label.
- With no clips and no filter set it says „Nie ma jeszcze klipów.”; „Brak klipów dla wybranych filtrów.” only when a filter is set. The match list does the same.
- Clips without a match appear in the same list.

### LIB-02 Filter the clip library
As any signed-in user, I filter clips, so that I can find the ones I need.

- Filters: match, referee (or „Cały zespół”), category, quarter (or „Nieustalona”), described („Opisane” / „Nieopisane”), rating (any rating, a given verdict, or „bez ocen”), source („z meczów” / „bez meczu”), tags, group, and a date from which clips count.
- Tags: a clip must carry all the chosen tags.
- All filters combine.

### LIB-03 Filter the clips of one match
As any signed-in user, I filter the clips of a match on its page, so that I can focus on one recording's decisions.

- The „Klipy” section of the match page filters by referee, category, quarter, described, rating and tags.
- „Filtruj klipy meczu” opens the clip library limited to this match.

### LIB-04 Select clips for a share link
As a user who may share clips, I select several clips in a list and share them together, so that one link covers a set of decisions.

- „Udostępnij wybrane” creates the link for the chosen validity in days (see SHR-01). „Wyczyść zaznaczenie” empties the selection.
- A selection can hold no more than 30 clips.

## 11. Public share links

Shared pages are read-only, need no login, and show no user data. Links expire; there are no permanent links. Each link has a code that is shown only once, when it is created.

### SHR-01 Share clips with a link
As a coach, an admin, or the referee who marked a clip, I create one public link for up to 30 clips, so that a colleague without an account can watch them.

- Validity: 1, 7 or 30 days. The default is 7 days.
- Only cut clips can be shared. If any clip is not allowed or not cut, the whole link is refused and the message names the problem.
- A coach or admin can share any clip. A referee can share only the clips they added.

### SHR-02 Share a whole recording
As an admin, a coach, or a referee of the match (crew member or creator), I share a whole recording with a link, so that a colleague can watch the full match.

- Validity is 1, 7 or 30 days, and the link never outlives the recording's own retention date.
- The visitor can play the working copy and download it as „Pobierz nagranie”.

### SHR-03 Open a shared link
As a visitor with a link, I watch the clips or the recording without an account, so that I can review the decisions.

- A clip link lists its clips with position, category, level and file name. Each plays on the page.
- A link with one clip offers that clip for download. A link with several clips offers „Pobierz klipy jako ZIP”.
- A recording link plays the working copy and offers its download.

### SHR-04 Dead links
As a visitor, I am told clearly why a link does not work, so that I can ask the sender for a new one.

- An unknown, expired or revoked link gets the same answer in every case: „Link nie istnieje, wygasł albo został unieważniony.” on the share page, and the page „Link jest nieaktywny” with „Poproś osobę, która go przesłała, o nowy.” for file addresses.
- A link whose recording is gone answers „Nagranie jest niedostępne” with the reason: removed by the retention rule, expired, not yet ready, or missing on the server.

### SHR-05 Revoke a link
As the creator of a link, or as an admin, I revoke it, so that people with the link lose access.

- „Unieważnij” asks „Unieważnić link?” and warns that people with the link lose access, while downloaded files remain with them.
- The link's creator, the coordinator and coaches of the workspace whose content it shows, and admins can revoke it, also in an archived workspace.
- Removing a person from a workspace revokes their public links to its content; their links to other workspaces keep working (WS-05).

### SHR-06 Views and busy server
As the creator of a link, I see how many times it was opened, so that I know whether it is used.

- The count increases only when the link page is opened, not for files, ZIP downloads or repeated requests.
- At most 2 ZIP packages are built at the same time. A visitor who asks for a third gets „Paczka jest przygotowywana” and is asked to try again in a few seconds.

## 12. Training sets

Training sets are described in [docs/training-sets.md](training-sets.md). The stories are not copied here.

| ID | Title | Note on today's code |
|---|---|---|
| TS-01 | Create and edit a set | Matches the doc. Name up to 100, description up to 1,000 characters. |
| TS-02 | Add a clip to a set | Matches the doc. Only cut clips; a clip joins a set at most once. |
| TS-03 | Training note per clip | Matches the doc. The note is limited to 5,000 characters. |
| TS-04 | Order and remove clips | Matches the doc. |
| TS-05 | Pin a set to training groups | Matches the doc. |
| TS-06 | List of sets | Matches the doc. Sorted by name, 25 per page. |
| TS-07 | View a set clip by clip | Matches the doc. |
| TS-08 | Hidden names | Matches the doc. The download file name is taken from the function when names are hidden. |
| TS-09 | Deleted clips | Matches the doc: a deleted clip leaves every set; the set stays. |

## 13. Training groups, group review and watching together

Training groups are described in [docs/training-groups.md](training-groups.md). The stories are not copied here.

| ID | Title | Note on today's code |
|---|---|---|
| TG-01 | Create and edit a group | Matches the doc. The creator becomes its coach. |
| TG-02 | Add and remove referees | Matches the doc. Only accounts with the referee role can be added. |
| TG-03 | Add another coach | Matches the doc. The last coach cannot be removed; the message is „W grupie musi zostać co najmniej jeden szkoleniowiec.”. |
| TG-04 | See the referees in my groups | Matches the doc. A coach who does not lead a group gets no page for it. |
| TG-05 | Admin sees and edits all groups | Matches the doc. |
| TG-06 | See referee activity in a group | Matches the doc. The period is 7, 14, 30 or 90 days; default 14. |
| TG-07 | See described clips not yet rated by me | Follows the doc's implementation notes, not the story text: the list takes clips from the group's matches, whoever wrote them. Admins can open it too. |
| TG-08 | Filter matches and clips by group | Matches the doc. |
| TG-09 | See my groups and their leaders | Matches the doc. |
| TG-10 | Get notified when added to a group | Matches the doc. |

### GRV-01 Review undiscussed clips of my groups
As a coach of a group, I see the described clips from my group's matches that I have not rated, so that I can give my opinion where it is missing.

- The list „Klipy do oceny” is reached from the group page and shows the newest described clips first, 50 per page.
- Rating a clip removes it from my list only. Another coach's rating does not remove it.
- An admin can open the list too. Referees, and coaches who do not lead the group, cannot.
- Leading a group needs the coach role in the group's workspace. A group coach who loses that role cannot open or manage the group until the role is given back.

### GRV-02 Empty review list
As a coach, I am told when nothing waits for my rating, so that I know the list is up to date.

- The page says „Nie ma klipów czekających na Twoją ocenę.” when the list is empty.

### WAT-01 Open a watching room
As any signed-in user who may view a recording, I start a shared viewing room („Oglądaj razem”), so that a group can watch the same moment together.

- A room can be opened only for a recording that is ready and not removed.
- At most 30 rooms exist at once in the whole app, and each user may hold at most 3 open rooms. A fourth attempt gets „Za dużo otwartych pokoi — zamknij nieużywane albo spróbuj za chwilę”.
- „Link do pokoju” and „Kopiuj link” let others join.

### WAT-02 Follow the leader
As a participant of a room, I watch in step with the room leader, so that everyone sees the same moment.

- A room holds up to 10 participants.
- The page says „Odtwarzanie zsynchronizowane z prowadzącym”. The leader's play, pause and seek moves everyone.
- „Przekaż sterowanie” hands the lead to another participant. „Oglądaj samodzielnie” detaches me from the room; „Wróć do synchronizacji” rejoins it. „Opuść pokój” leaves.

### WAT-03 Room closes
As a participant, I know that a room can disappear, so that I can open a new one when needed.

- An empty room closes after 10 minutes.
- A leader whose connection drops keeps the lead for 10 seconds, so that a reload does not hand it over.
- A server restart closes all rooms; clients reconnect and find the room gone.
- A participant who may no longer view the recording is disconnected.

## 14. Assessment sheets (Arkusz oceny sędziów)

### SHT-01 Open an assessment sheet
As a coach, I open an assessment sheet for a match, so that I can rate the crew.

- Only the coach role can open a sheet. An admin without the coach role cannot.
- The match must have a crew; otherwise the page says „Ten mecz nie ma obsady — najpierw wpisz sędziów (Edytuj mecz).”.
- One sheet exists per coach and match. Opening it again opens the same sheet.

### SHT-02 Fill in the sheet
As the coach who opened a sheet, I rate each referee of the crew on the criteria, so that the assessment is recorded.

- Columns are the crew members (CC, U1, U2) as they were when the sheet was opened.
- All ratings, recommendations and notes are free text, up to 5,000 characters each; there is no fixed scale.
- Rows are the active sheet elements from the dictionary (see ADM-06) at that time.
- Each column has an overall rating („Ocena ogólna”) and a crew recommendation („Rekomendacja obsadowa”); each element has its own cell.
- Also: „Uwaga o parze sędziowskiej” (crew note) and „Wynik” (up to 50 characters), and „Stopień trudności” with „łatwy”, „normalny” or „trudny”.

### SHT-03 Save a draft or publish
As the coach, I save a sheet as a draft, or publish it, so that the crew sees it when I am ready.

- A draft can be saved without a difficulty.
- Publishing requires the difficulty: without it the server answers „Wybierz stopień trudności — bez niego arkusza nie można opublikować.”.
- Publishing notifies the crew (see NTF-03). After publishing, the author can still change the sheet; the button then reads „Zapisz zmiany”.

### SHT-04 Who sees a sheet
As a coach or a referee, I see only the sheets I am allowed to see, so that drafts stay private.

- The author always sees their own sheet.
- A published sheet is visible to other coaches, to admins, and to crew members whose slot is linked to an account.
- A draft is visible only to its author. Everyone else gets „Nie ma takiego arkusza”, the same answer as for a sheet that does not exist.

### SHT-05 Crew changed after opening
As the coach of a draft, I see when the crew of the match has changed, so that I can refresh the sheet.

- The draft lists the changes: „nowy w obsadzie”, „zmieniona funkcja”, „nie ma już w obsadzie”.
- „Zapisz i odśwież obsadę” updates the columns to the current crew. A column that holds typed text is kept, with a note to remove the text first.
- A published sheet keeps its crew; it is not refreshed.

### SHT-06 Delete a sheet
As an admin, or as the author of a draft, I delete a sheet, so that a wrong or abandoned sheet is removed.

- An admin can delete any sheet. A coach can delete only their own draft; a published sheet cannot be deleted by its author.

### SHT-07 Sheet dictionary changes do not rewrite sheets
As an admin, I rename or retire a sheet element, so that the dictionary stays tidy without changing old sheets.

- Renaming an element does not change sheets that already use it.
- A deactivated element is not offered on new sheets.
- An element used by any sheet cannot be deleted.

## 15. Self-assessments (Samoocena sędziego)

SAM-01 to SAM-05 apply in a workspace that has the self-assessment sheet (SAM-08).

### SAM-01 Write a self-assessment of a match
As a referee in a match's crew, I write a self-assessment of that match, so that I reflect on my own work.

- The button „Wypełnij samoocenę” on the match page is shown only when my account is in the crew.
- One self-assessment exists per referee and match. Opening it again opens the same one.

### SAM-02 Write a self-assessment of a match outside the app
As a referee, I write a self-assessment of a match that is not in the app, so that I can reflect on it anyway.

- The form „Nowa samoocena: mecz spoza systemu” takes the header as typed, and the league from the active list. „Załóż samoocenę” creates the draft.
- Only referees can start one; coaches and admins cannot start it without the referee role.

### SAM-03 Fill in the self-assessment
As the author of a draft, I fill in the header, the clip rows and the answers, so that the assessment can be submitted.

- The header fields come from the match when it is in the app, or are typed for a match outside it.
- Clip rows are the clips of the match not yet on the sheet, or manual rows („Dodaj wiersz ręcznie”). Each row has a name and a description; „Wstaw opis z klipu” copies the clip's description.
- Rows can be moved up or down or removed.
- Three questions are answered in free text: „Co uważam o swoim sędziowaniu? …”, „Co było dobre w tym meczu i co chciałbym zachować…”, „Co było złe w tym meczu i co chciałbym zmienić…”.

### SAM-04 Submit a self-assessment
As the author, I submit a finished self-assessment, so that coaches can read it.

- Submitting requires: the match date; at least 3 clip rows („Dodaj co najmniej 3 klipy”); a name and description for every clip row; an answer to each of the 3 questions.
- Missing items are listed all at once. A draft is kept when submitting fails, and the message says „Nie wysłano samooceny. Szkic został zapisany.”.
- A submitted self-assessment is read-only for its author.

### SAM-05 Edit or reopen a self-assessment
As the author of a draft, I change or delete it; as an admin, I reopen a submitted one, so that a mistake can be corrected.

- Only the author can edit or delete, and only while it is a draft.
- An admin can reopen a submitted self-assessment („Przywróć do edycji”), which returns it to draft for the author.

### SAM-06 Who sees self-assessments
As a referee, I see my own self-assessments; as a coach or admin, I also see the submitted ones, so that the list is useful and drafts stay private.

- The „Samooceny” list has two parts: my own (including drafts) and the submitted ones, which coaches and admins see, 25 per page.
- Any other user gets „Nie ma takiej samooceny”, the same answer as for a missing one.

### SAM-07 Export a self-assessment
As the author, or as a coach or admin who may see it, I export it as a PDF, and after submission also as a ZIP with the clips, so that it can be filed.

- „Pobierz PDF” downloads the PDF; „Drukuj” prints the page from the browser.
- „Pobierz ZIP (PDF + klipy)” is offered only after submission.
- If the server cannot render PDFs, the page says „Eksport do PDF jest niedostępny na tym serwerze. Użyj „Drukuj”.”.

### SAM-08 Choose the organizations that have the sheet
As an admin, I turn the self-assessment sheet on or off for a workspace, so that only the organizations it was written for use it.

- The switch „Arkusz samooceny” is on „Administracja” → „Organizacje”. A new workspace has it off. It is written to the activity log and refused for an archived workspace.
- Without the sheet nobody starts a self-assessment in that workspace, and the existing ones are read-only: viewing, PDF and ZIP stay; editing, submitting, deleting and reopening do not. Nothing is deleted.
- No create action is shown there, and „Samooceny” is in the menu only when there is something to see.

## 16. Referee profile

### RPF-01 View a referee profile
As any signed-in user, I open a referee's profile, so that I see their work in one place.

- Any referee account has a profile. It shows the number of matches, clips with rated and unrated counts, verdict counts, tallies per match and per category, recent clips, ratings and comments, and the groups the referee is in.
- The period is „ten sezon” (default, from August), „ostatnie 30 dni”, „ostatnie 90 dni” or „cały czas”.
- An unknown referee answers „Nie ma takiego sędziego”.

### RPF-02 Open my own profile
As a referee, I open „Mój profil” from the menu, so that I see my own numbers quickly.

- „Mój profil” is shown only to accounts with the referee role.
- It shows the same content as RPF-01 for my own account.

## 17. Notifications and e-mail digest

### NTF-01 Read notifications
As a signed-in user, I see what happened to my work, so that I can react.

- The bell shows the unread count („Powiadomienia: N nowe/nowych”). The page „Powiadomienia” lists 50 per page.
- Each item shows its kind (for example „nowa ocena klipu”, „komentarz do klipu”, „opublikowany arkusz oceny”, „dodano Cię do grupy”, „wysłana samoocena”, „prośba o dołączenie do organizacji”), the person who acted (or „Ktoś”), the context, the moment and the verdict where it applies.
- „Oznacz wszystkie jako przeczytane” marks all as read.

### NTF-02 Open a notification
As a signed-in user, I open a notification to go to what it is about, so that I can act on it.

- Opening marks the notification as read and opens its target (the match, clip, sheet, self-assessment or group). Other notifications for the same target are marked read too.
- A plain link or a preview does not mark anything as read.
- A target in another of the user's workspaces also selects that workspace (WS-07).
- Other users' notifications answer „Nie ma takiego powiadomienia”.

### NTF-03 Who is notified
As a user, I am notified when someone reacts to my work, so that I do not miss it.

- A new rating or changed verdict: the crew of the match, the clip's author and earlier commenters.
- A comment on a clip: the same people. A comment on a match: the crew, the match creator and earlier commenters.
- A published sheet: the crew members who may see the sheet.
- A submitted self-assessment: the coaches of the groups the author belongs to as a referee.
- Being added to a group: the added person.
- A new request to join a workspace: its coordinator, its coaches and the admins. It disappears once the request is decided, and there is no e-mail for it.
- Nobody is notified about their own action.

### NTF-04 Notifications expire
As a user, I know that old notifications disappear, so that the list stays short.

- Read notifications are deleted after 30 days; unread ones after 90 days.

### NTF-05 Choose e-mail summaries
As a signed-in user, I choose whether to get a daily e-mail summary and which events it covers, so that I get only what I need.

- „Ustawienia powiadomień” has the master switch „Wysyłaj codzienne podsumowanie e-mailem” and six event switches: „Nowe opisane klipy w meczach sędziów z moich grup”, „Nowe mecze sędziów z moich grup”, „Komentarze i oceny dotyczące mnie”, „Opublikowane arkusze oceny moich meczów”, „Dodanie mnie do grupy” and „Wysłane samooceny sędziów z moich grup”.
- Group-related switches are shown only to coaches and admins.
- „Zapisz ustawienia” saves them.

### NTF-06 Daily e-mail summary
As a user with the summary switched on, I get one e-mail a day at 07:00 Warsaw time, grouped by match, when there is something to report.

- No mail is sent on days with nothing to report.
- A failed send is retried at the next check with the same content.
- Without a configured mail server, no summaries are sent.
- An admin sees „Wyślij mi testowe podsumowanie”, which sends the last 24 hours to the admin's own address at once, even when empty, and shows the result or the error on the page.

### NTF-07 Unsubscribe from summaries
As a recipient of a summary, I switch off all summaries from the e-mail, so that I stop getting them.

- The mail footer has „Zmień ustawienia” (sign-in needed) and „Wyłącz wszystkie maile”.
- The unsubscribe page („Wypisz z podsumowań”) needs no sign-in. Opening the link only shows the page; the button does the switch off, so mail scanners that open links do not unsubscribe anyone.
- Unsubscribing clears the master switch and keeps the event choices.
- A link that does not match any account shows an invalid-link state.

## 18. Administration

Admin pages are under „Administracja”. The menu item is shown when the user may open at least one area.

### ADM-01 Open administration
As an admin, I open the administration page, so that I reach the areas I may use.

- Sections, all for admins only: „Użytkownicy”, „Organizacje” (section 19), „Kategorie klipów”, „Elementy arkusza”, „Ligi”, „Tagi”, „Retencja i dysk”, „Trwające” (activity) and „Dziennik” (audit log).
- The dictionaries are shared by all workspaces, so coaches use them but do not change them.

### ADM-02 Create an account with an invite link
As an admin, I create an account for a new user, so that the user can set their own password.

- The form asks for e-mail (valid and unique), name (required, up to 100 characters) and at least one role: „administrator”, „szkoleniowiec” or „sędzia”.
- „Utwórz konto i link” creates the account and shows a link, with „Skopiuj link do ustawienia hasła”, valid for 7 days.
- The new account joins the administrator's current workspace, and its coach and referee roles apply there. With two or more workspaces the form names that workspace.
- Creating a new link for the same account makes the older unused link useless.

### ADM-03 Change roles, activate and deactivate
As an admin, I change an account's roles or switch it off, so that access matches the person's current role.

- Roles can be changed with „Zapisz role”. An account keeps at least one role.
- The list shows and saves coach and referee roles of the administrator's current workspace; „administrator” and deactivation apply everywhere. An account outside that workspace cannot be given a coach or referee role there.
- The last active admin cannot lose the admin role or be deactivated: the server answers „Musi zostać co najmniej jeden aktywny administrator.”.
- „Dezaktywuj” ends all sessions of the account and stops sign-in. „Aktywuj” restores access.
- A new link cannot be made for an inactive account: the server answers „Konto jest nieaktywne — najpierw je aktywuj.”.

### ADM-04 Send a new password link
As an admin, I give an existing user a fresh link to set their password, so that a locked-out user can get back in.

- The link is valid for 7 days. Its purpose is „reset hasła” for an account that already has a password, and „aktywacja konta” otherwise.
- A new link makes the previous unused link useless.

### ADM-05 Manage categories
As an admin, I maintain the clip categories, so that describers choose from a clear list.

- Categories are grouped under the fixed groups „Faule”, „Naruszenia”, „Bez gwizdka”, „Mechanika” and „Inne”.
- A name is required, up to 100 characters, and unique across names and aliases. Each alias is up to 60 characters, must contain a letter or digit, and the aliases of one category up to 1,000 characters together.
- The names „CC”, „U1” and „U2” are reserved, because they mean referees in notes.
- A category can be deactivated, reactivated and moved up or down. It can be deleted only when no clip uses it.
- The custom category („własna”) cannot be deleted or deactivated.

### ADM-06 Manage sheet elements
As an admin, I maintain the criteria of the assessment sheet, so that sheets use the current list.

- A name is required, up to 100 characters, and unique.
- Elements can be renamed, deactivated, reactivated and moved. A deactivated element is not offered on new sheets.
- An element used by any sheet cannot be deleted.

### ADM-07 Manage leagues
As an admin, I maintain the list of leagues, so that matches are filed under the right level.

- A name is required, up to 100 characters.
- Renaming to the name of an existing league offers „Połącz z istniejącą ligą o tej nazwie” and moves the matches over.
- A deactivated league stays on the matches that use it but is not offered for new ones.
- A league can be deleted only when no match and no clip without a match uses it.

### ADM-08 Manage tags
As an admin, I maintain the tags of clips, so that clips are described the same way.

- A tag has a code (up to 12 characters: letters without Polish diacritics, digits, and hyphens), a name (required, up to 100 characters) and a description (up to 500 characters).
- Tags can be reordered. The page shows how many clips use each tag.
- Deleting a tag removes it from all clips, and the page reports how many clips lost it.

### ADM-09 Retention and disk
As an admin, I decide how long full recordings are kept, and I watch the disk, so that the server does not run out of space.

- The retention period is 1 to 365 days from upload; the default is 30 days. Clips are kept after their recording is removed. Recordings of an archived workspace are not removed (WS-08).
- „Przelicz” applies a new period to recordings already uploaded; the page says how many are already past the new date.
- „Usuń pełne nagranie” removes one full recording now; its clips stay.
- The page shows disk usage (free, reserved, drafts, originals, clips) and the list of refused uploads, which is kept for 30 days and flagged after 7 days. Admins can clear the list or delete single entries.

### ADM-10 Watch running work
As an admin, I see what the server is doing now, so that I can intervene.

- „Trwające” lists uploads in progress, the conversion queue, the state of the worker and recent failures.
- „Przerwij wgrywanie” stops an upload and frees its reserved space.

### ADM-11 Read the audit log
As an admin, I look up who did what and when, so that I can investigate a problem.

- „Dziennik” lists actions with time, user, action, target, result code and IP address.
- Filters: user, action, „Tylko błędy (kod 400 i wyższy)”, period and dates. „Wyczyść” resets them.
- Entries are kept for 90 days.

## 19. Workspaces („Organizacje”)

A workspace is an access boundary: its matches, clips, sheets, self-assessments, training sets and groups are visible to its members and to administrators only. The one exception, shared matches (WS-09 to WS-11), is switched off by default. The design is in [workspaces.md](workspaces.md).

### WS-01 Create a workspace
As an admin, I create a workspace, so that a group of people can work in its own space.

- „Administracja” → „Organizacje” lists every workspace with its coordinator and number of members.
- „Utwórz organizację” asks for a name: required, up to 100 characters, unique regardless of letter case. The new workspace has no coordinator and no members.
- There is no renaming or deleting.

### WS-02 Assign the coordinator and add people
As an admin, I name the coordinator and add existing accounts, so that the workspace has people and one of them is in charge.

- On the workspace page the admin picks „Konto koordynatora” from the active accounts and saves it. The account becomes a member. A workspace has one coordinator.
- The previous coordinator stays a member and keeps only the roles given to them explicitly.
- „Dodaj istniejące konto” adds an active account as a referee. New people join through an invite link (WS-03, WS-04) or are created under „Użytkownicy” (ADM-02).
- An account that is waiting for approval is not offered there: its request is approved or rejected instead.

### WS-03 Create an invite link
As a coordinator or coach, I create an invite link to my workspace, so that many people can ask to join with one link.

- „Organizacja” → „Linki z zaproszeniem” → „Utwórz link”. Admins can do the same for any workspace.
- The link is shown once, with a copy button. Only a hash of it is stored, so it cannot be read again; a lost link is revoked and replaced.
- One link serves many people and is valid for 7 days. A workspace can have several links at once.
- The list shows the valid links with their expiry, creation time and author. „Unieważnij” asks for confirmation.
- A revoked or expired link admits nobody new, including people who asked for a confirmation e-mail and have not used it yet. Requests already waiting stay.
- A link is revoked automatically when its author can no longer manage links there: removed from the workspace, no longer its coach or coordinator, or deactivated (then all their links). An admin keeps them unless deactivated.
- The app does not send the link itself; the coach passes it on.

### WS-04 Join through an invite link
As an invited person, I join a workspace through the link, so that I can work in it after approval.

- The page „Zaproszenie” shows the name of the workspace.
- A signed-in user presses „Dołącz”. Someone with an account can sign in on the same page first.
- Someone without an account types only an e-mail address („Nie mam konta” → „Wyślij link”). The answer is the same for every address: „Wysłaliśmy wiadomość z dalszymi krokami…”.
- A new address gets a link to „Załóż konto”, where the person types name and password (10 to 256 characters). The link works once and for 24 hours; asking again replaces it. No account exists before that.
- An address that already has an account gets a mail saying to sign in and open the invite link; the mail contains no link. A deactivated account gets no mail.
- Joining gives a pending membership with the referee role. Until approval the person sees only the workspace name and that the request is waiting („Czekasz na zatwierdzenie”): no content, no member list, no notifications or e-mail summary of that workspace, and nobody can pick them in forms there.
- The coordinator, coaches and admins see the waiting requests with name and e-mail address on the workspace page and get a notification. „Zatwierdź” makes the person an active member; „Odrzuć” asks for confirmation and removes the request. The account itself stays, and may ask again while a link is valid. No mail is sent about the decision.
- An active member who opens the link keeps their roles. A deactivated account cannot join or be approved.
- A pending membership can only be approved or rejected: adding the account, naming it coordinator or editing its roles does not activate it.
- Asking is limited per address, per link, per client address and for the whole app; over a limit the page says to try later (the per-address limit is silent).

### WS-05 Appoint coaches and manage members
As a coordinator or coach, I manage the members of my workspace, so that trusted people have the right roles.

- „Organizacja” in the menu (coordinator, coaches, admins) lists the members of the current workspace with their roles. Only admins see e-mail addresses there.
- The coordinator and admins appoint coaches („Mianuj szkoleniowcem”) and take the role away.
- The coordinator, coaches and admins give and take the referee role. A coach cannot change the coordinator.
- They also decide about requests to join and manage invite links (WS-03, WS-04).
- „Usuń z organizacji” asks for confirmation. A coach can remove members who are neither coaches nor the coordinator; the coordinator can remove everyone but themself; only an admin can remove the coordinator.
- Coordinators and coaches see no account outside their workspace.
- A removed member loses access at once, their selected workspace is forgotten and they leave its training groups. A group left without a coach passes to the coordinator, if there is one. Their unfinished uploads there are discarded. Their public share links to content of the workspace are revoked (the confirmation says so), and so are their invite links (WS-03). Matches, crew slots, clips, ratings, sheets and self-assessments stay.

### WS-06 See only the current workspace
As a member, I see only the content of the current workspace, so that other work stays out of my view.

- Lists, filters and pickers show the current workspace. Notifications and the e-mail summary cover every workspace of the member.
- Content of a workspace the user is not a member of answers as if it did not exist.
- An account without any workspace can sign in and sees only the notice „Brak organizacji”, or „Czekasz na zatwierdzenie” while a request to join is waiting (WS-04). It gets no names from the shared dictionaries (categories, leagues, tags) and no job counts either.

### WS-07 Switch between workspaces
As a member of several workspaces, I switch between them, so that I can work in each one.

- The switcher „Organizacja” appears in the sidebar, or in the menu on a phone, only when there are two or more workspaces to choose from. Admins can choose any workspace.
- The choice is kept with the sign-in session. Without a choice the first workspace of the account that is not archived is used; an archived one only when the account has no other (WS-08).
- Switching reloads the list on screen; from the page of one object it goes to „Mecze”. A form with unsaved text can refuse the switch.
- Opening a link to something in another of my workspaces opens it and selects that workspace.
- Other open tabs of the same browser follow: lists reload, and a form for new content or the page of one object warns that the workspace changed.
- A rating, comment, assessment sheet or self-assessment sent from a tab that still shows another workspace is refused with a message to copy the text and reload.

### WS-08 Archive a workspace
As an admin, I archive a workspace, so that it stops being used without losing data.

- On the workspace page „Zarchiwizuj organizację” asks for confirmation and says how much queued or unfinished work will wait. Only global administrators archive; „Przywróć organizację”, also confirmed, undoes it. Both are written to the activity log.
- An archived workspace is read-only for everybody, admins included: the server refuses every change to its content and settings with „Organizacja jest zarchiwizowana…”. Members keep reading, playing (also in a watching room) and downloading.
- What stays possible only takes access away or concerns one person: revoking public share links and invite links, removing a member, rejecting a request to join, deactivating an account, marking notifications read, switching the workspace, personal settings.
- Public share links keep working until they are revoked or reach their own expiry date. New ones cannot be created.
- Invite links admit nobody: the pages „Zaproszenie” and „Załóż konto” say the workspace is archived, and waiting requests cannot be approved.
- Removing a member of an archived workspace hands nothing over to the coordinator and keeps their unfinished uploads.
- Nothing is deleted. The retention rule and the clean-up of abandoned uploads skip the workspace; a tag used on its clips cannot be deleted, and renaming a league leaves its matches with the old name.
- Queued conversions and cuts wait in the queue; one that is running when the workspace is archived is dropped and queued again. Unfinished uploads cannot be continued or cancelled.
- After a restore the queued work runs, and the deadlines of recordings and unfinished uploads are moved by the time spent in the archive.
- Screens say „Organizacja … jest zarchiwizowana” and hide actions that would be refused. The switcher, the phone menu and „Administracja” → „Organizacje” mark the workspace „zarchiwizowana”.
- While the selected workspace is archived, „Użytkownicy” (ADM-02) creates accounts in the first workspace that is not, and names it. When all are archived, only administrator accounts can be created.

### WS-09 See matches my referees officiated elsewhere
As a member, I see every match one of my workspace's referees was in the crew of, whichever workspace it was added in, so that their whole work can be reviewed. Only with shared matches switched on.

- A match shows in its own workspace and wherever a crew referee with an account is an active member, with its recordings, clips, descriptions, tags and scoresheet files. Clips added without a match are not shared.
- It is marked „Mecz z innej organizacji” in the lists and on the pages of the match, recording and clip.
- It counts in filters, referee profiles, group activity and the review queue of the workspace.
- When no crew referee belongs to the workspace any more, the match disappears from it. What the workspace wrote is kept and comes back with them.
- The invite, registration and approval screens say that the workspace will see a referee's whole match history, with recordings and co-referees.

### WS-10 Assess a shared match on my side
As a coach or referee, I comment, rate, fill sheets and use clips of a match from another workspace, without anyone there seeing it. Only with shared matches switched on.

- Comments, ratings, sheets, self-assessments and training sets stay in the workspace they were made in.
- Editing or deleting the match, uploading, quarter marks, scoresheet files, clips, public links and downloading the recording are possible only in the workspace the match belongs to. Elsewhere the app does not offer them and the server refuses them, for admins too.
- Notifications and the e-mail summary follow the workspace where the event happened; opening one selects it.

### WS-11 Delete and archive shared matches
As a member of the workspace a match belongs to, I keep control of it without destroying other people's work by accident. Only with shared matches switched on.

- When another workspace has written something on a match, recording or clip, only a coach or admin of its own workspace can delete it.
- Before deleting a shared match the app warns that other workspaces' work on it would go too, whether or not there is any.
- Archiving the match's workspace freezes the match and its content; others still write their own comments, ratings, sheets, self-assessments and sets.
- Archiving another workspace freezes only what it wrote; deleting something that would take that along is refused.
- Retention of recordings follows the match's own workspace.

## Not covered / unclear

Features described in the older docs but not found in the code, and behaviour that was not confirmed:

- **Hidden in the MVP but present in code**, switched on only with `REFCLIPS_V2_FEATURES`: clip boundary editing ("Wytnij zakres", "Podgląd zakresu", the range editor of a clip) and ZIP export of selected clips with a `opisy.csv` file. No stories were written for them. The feature catalogue marks ZIP export as done; it is not available in the default build.
- **Video sources** (Veo, YouTube links, several cameras synchronised into one match): the code accepts uploaded files only. No YouTube download and no multi-camera sync were found.
- **Referee statistics, PDF reports, a mobile app and an integration with the crew system** are version 3 items in the specification, not implemented.
- **Search by tags and model ratings in the training library** (feature catalogue G-06): the clip list filters by tags, but no model rating or training-library search was found.
- **Test-yourself mode and sharing a set with a link** for training sets: listed as out of scope in the training sets doc, not in code.
- **Change password while signed in**: no route was found; a password changes only through a link (ACC-03, ACC-04).
- **Digest mail footer and text** are taken from the mail templates; the mail content itself was not sent or inspected.
- **Limits set by the server**: the 8 GB upload limit, the disk safety margins and the retention default are defaults in the configuration; a deployment may change them. Stories give the default.
