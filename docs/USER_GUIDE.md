# EOB review: user guide for the billing team

This tool reads paper and PDF EOBs for you. It posts the ones it is sure about and puts the rest in front of you with the problem marked. You don't need a developer to use it.

## Getting documents in

You have two ways:

- **Upload:** open the review screen, click **Upload EOB PDFs** and choose one or more files.
- **Drop-off:** scanned EOBs sent to the intake address go through the n8n intake workflow automatically.

Uploading the same file twice is safe; the tool recognises it and keeps one copy.

Put your name in the **Reviewer** box at the top right. It's recorded against everything you do.

## What the statuses mean

| Status | Meaning | What you do |
|---|---|---|
| Queued / Processing | Being read. Scans take a couple of seconds each. | Nothing |
| **Ready to post** | Every field was read, and every check passed: the lines add up, the totals match, the NPI and member ID are valid. | Check it if you want, then **Approve as extracted** |
| **Needs review** | Something didn't add up, or the payer's layout is one the tool can't read yet. | Fix the fields marked in red and **Save and approve** |
| Approved | Final. Included in the posting export. | Nothing |
| Failed | The file could not be processed (for example, a damaged PDF). | Tell the team lead |

## Reviewing a document

1. Click the file name. The page appears on the left and the fields on the right.
2. The red box lists each check that failed, for example *"an E/M visit (99214) is billed as 1 unit, not 11"*, and the fields involved are outlined in red.
3. Compare those fields with the page and correct them.
4. If you want, add a short note, for example *"OCR read 1 as 11"*. It goes in the audit log.
5. Click **Save and approve**. If the numbers still don't add up, the tool won't save. It tells you which check still fails, so nothing wrong can be posted.

When a layout is unknown, the fields may be empty. Key them in from the page on the left, adding lines with **Add line**.

## Posting

Approved documents are exported for the practice management system from `/export/remittance.csv`, one row per service line. Your team lead runs the export.

## Alerts

Every 15 minutes the team channel gets a message when EOBs are waiting for review, with how many there are and the oldest one.

## The policy assistant

Open **Policy assistant** and ask a question in plain English, for example *"How long do we have to appeal a Northwind denial?"* or *"What should we check first on a CO-197?"*.

- It answers only from our payer manuals and SOPs, and lists the sections it used. Check the section before acting on it.
- If the library doesn't cover your question, it says *"The policy library doesn't cover this."* It does not guess.
- It doesn't know anything about a specific patient or claim, and you should never paste patient details into it.

## Privacy

- Patient names, member IDs, claim numbers and dates are removed before any document is sent to the AI model, and put back inside our own system.
- Every time someone opens, corrects, approves or exports a document, it is logged with their name and the time.
- PDFs are deleted 30 days after approval. The posted data stays.
- If you think patient information went somewhere it shouldn't, tell the privacy officer within 24 hours.
