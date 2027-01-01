# Import chats: Claude and ChatGPT, by a button

**Why.** People who move to an agent of ours leave years of chats behind. Both services give them an export; this makes
each chat in it a chat of theirs here: in the list under its old name and date, opened and gone on with like any other.
**No model takes part**: it costs no tokens, gives the same result each time, and nothing said in an old chat can steer it.

`cycls.Web().auth(...).import_chats()` turns it on. It is done once, so it stays out of the menus:
**Settings > General > Import from Claude or ChatGPT**, and a link under an empty chat list, gone with the first chat.

## Shape

1. The window sends each file to `PUT /import-chats/{name}`. It waits in `.import/{person}/`, a managed slot
   (`paths.MANAGED`): no tool, no bash command, no `/files` request and no teammate reaches it. It goes when the import
   ends, or after 48 hours. An import waiting for another reads what is there once its turn comes.
2. `POST /import-chats` starts the reader and answers with a JSON line a step: `{"done", "of"}`, then `{"result"}` or
   `{"problem": {"code"}}`. The client puts the codes in words (`import-chats.tsx`).
3. **The reader** (`import_chats/export_reader`) is a program of its own: standard library only, 600 MB of memory at
   most (`RLIMIT_AS`), a lower priority than the server's, none of its environment but `PATH` and the like, one at a
   time in a container. It streams a zip's members and gives a chat a line, so a 1 GB export is never in memory whole.
   It runs as the server's own user, on its disk and network: what keeps it apart is its environment and its limits.
   An export that says it unpacks past 8 GB, or holds more than 20 zips inside zips, is refused before any reading; a
   reader silent 10 minutes, or running an hour, is stopped. It writes only new files, never through a link, and never
   outside the workspace: the person's own commands can leave a link in their folder. The zips inside a zip are copied
   to a folder of that run alone, on the workspace's disk, not the container's, which is memory.
   The files an import read go when it ends; one sent while it ran waits for the next.
4. **The server** (`import_chats/__init__.py`) turns each into turns and writes them: turns first, the index row last. A
   chat stopped halfway is in no list, and the next import does it over.

## What a moved chat is

- Id: `claude-…` / `chatgpt-…`, made from the service's own, so the same chat is never added twice.
- Its index row has `source`, `sourceUpdated` (its date there) and `files` (they came along). `updatedAt` starts equal to
  `sourceUpdated`; a message here moves it, which is how a chat that **went on here** is told apart. That one is never
  written over by a later export. A renamed or starred one keeps its name and star.
- In the list it looks like any other chat; opened, a line at its top says where it was held.
- Its first turn carries a line for the model alone (`state.MOVED`): where it was held, and that the replies are not its own.
- A document the assistant made is a `canvas` call with its result, so the chat shows the file's card. Files the person
  sent are attachments; Claude's export has their text, not the files, and the tile says "Text only" or "Not moved".
- The branch last used, as both services show it. Thinking, tool output and hidden messages stay out.

A chat longer than the model's window is compacted when it goes on, as any other (docs/notes/compaction.md).

## Files

Saved under `Claude/` or `ChatGPT/`, a folder a chat; `Projects`, `Artifacts`, `Memory.md`, `Custom instructions.md`, and
`Working files` for what Claude wrote for itself, beside them. A file already there is never written over: the same bytes
are the same file, others get a new name. **In a team workspace the box starts unticked**: a person's chats are theirs
alone there, but its files are open to everyone. Without them, a document's text stays in the message.

## Memory

What Claude remembered is given back with the result, whether or not the files were asked for, and the window shows it in a
box. **Nothing is added by itself**: memory shapes every answer and may be old, wrong or private, so the person reads it,
changes it, and presses Add. `POST /import-chats/memory` keeps it as a note of its own, `memory/from-claude` (20,000
characters at most), with a line in `memory/index` that leads the agent to it; the index keeps the shape it had. Added
again, it takes the old note's place. It is theirs alone, in that workspace, and Settings > Memory edits or deletes it.
An export without it, as ChatGPT's always is, leaves a place to paste what the other assistant answers when asked; the
window has the same place later, for one whose chats are already here.

Custom instructions stay a file: they are orders to another product.

## What the result says

What came, then **what the export itself left out**, counted as it is read: files the person had sent (`sent_gone`, or
only their text, `sent_text`), files made for them (`made_gone`) and artifacts it only links to (`links`). Claude's export
does not say which chat belonged to which project, so a project is a folder and its chats are in the list like the rest.

## Refused, with nothing written

A damaged zip, one with a password, a manifest without its files, no chats, and **a company's export** (more than one
person's chats would land in one list). A chat that can't be read is skipped and named; the rest come.

## Undo

`DELETE /import-chats` puts them in the trash for 30 days (`undone`), except those that went on here. Importing again
brings them back; one the person deleted by hand stays deleted. The files stay, in their folder.

## Not covered

ChatGPT Enterprise, Gemini, Copilot; group chats and design chats (counted in the result); the names of ChatGPT's
projects, which its export leaves out. No real ChatGPT export has been read yet: the layouts are from public parsers and
made-up files (`tests/agent/made_exports.py`). Claude's was checked on a real one.
