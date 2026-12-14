# Policy: Using AI Tools with Protected Health Information

This policy sets what our teams and our automations may send to AI tools, including large language models, and how PHI is protected along the way.

## What counts as PHI

Protected health information is any health or payment information that can be linked to a patient. On billing documents that includes the patient's name, member ID, account number, claim number, dates of service and date of birth, addresses and phone numbers. Amounts, procedure codes and reason codes are not PHI on their own, but they become PHI when they appear next to an identifier.

## The rule for AI tools

1. Only AI services covered by a business associate agreement (BAA) with us may receive PHI, and only through the approved company accounts. Never paste patient information into a personal or free AI account.
2. Even with a BAA, automations send the minimum necessary. Our document automations replace names, IDs and dates with tokens before any text goes to a language model, and put the real values back only inside our own systems.
3. Every automated call to a language model is logged with its purpose, the model, the token count and the cost. Logs must not contain the document text.
4. A model's output is never posted to a patient account or a payer without passing the same validation rules as human work, or a human review.

## Access and audit

Access to documents with PHI is limited to people whose job needs it. Viewing a document in the review tool, exporting data and approving an extraction are recorded in the audit log with the user and time. Audit logs are kept for 6 years.

## Retention

Uploaded source documents are deleted 30 days after their data has been posted. The extracted data stays in the practice management system under its own retention rules.

## Incidents

Anyone who suspects PHI was sent somewhere it should not go must report it to the privacy officer within 24 hours. The privacy officer decides whether it is a breach. If it is, affected individuals are notified without unreasonable delay and no later than 60 days after the breach is discovered.
