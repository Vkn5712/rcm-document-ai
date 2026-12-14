# Claim Adjustment Reason Code (CARC) Reference

This guide explains the claim adjustment reason codes our billing team sees most often on EOBs and electronic remittances, and what to do about each one. A code has two parts: a group code and a reason code. The group code says who carries the amount; the reason code says why it was adjusted.

## Group codes

- **CO (Contractual Obligation):** the provider absorbs the amount under the payer contract. Never bill the patient for a CO amount.
- **PR (Patient Responsibility):** the patient owes the amount, usually deductible, coinsurance or copay. Transfer it to the patient balance and send a statement.
- **OA (Other Adjustment):** used when neither CO nor PR applies, most often for prior payer amounts in coordination of benefits.
- **PI (Payer Initiated):** the payer reduced the claim for its own reason, and it is not a contractual write-off. Review before accepting.

## Contractual reductions

### CO-45: Charge exceeds fee schedule

The billed charge is above the contracted allowed amount. This is the normal contractual write-off and appears on almost every paid line. Post the difference between billed and allowed as a contractual adjustment. Only question a CO-45 if the allowed amount does not match the fee schedule loaded for that payer; in that case send it to the contract variance queue.

## Patient responsibility codes

### PR-1: Deductible

The amount applied to the patient's annual deductible. Move it to the patient balance. Early in the plan year expect larger PR-1 amounts.

### PR-2: Coinsurance

The patient's percentage share of the allowed amount after the deductible, for example 20 percent. Move it to the patient balance.

### PR-3: Copay

A fixed amount the patient owes per visit, usually collected at check-in. If the copay was collected at the front desk, apply that payment against the PR-3 amount rather than sending a statement.

### PR-204: Not covered under the patient's current benefit plan

The service is excluded from the patient's plan. The patient can be billed only if they signed a financial waiver before the service. Without a waiver, write it off and tell the front desk so they collect a waiver next time.

## Denials that need correction and resubmission

### CO-16: Claim lacks information or has submission errors

Something required is missing or invalid, for example a missing referring provider, an invalid diagnosis pointer, or a missing NDC for a drug. The remark code (RARC) on the remittance says what is missing. Correct the claim and resubmit it as a corrected claim, not as a new claim.

### CO-4: Procedure code is inconsistent with the modifier, or a required modifier is missing

Check the modifier rules for the payer. A common cause is billing an office visit on the same day as a minor procedure without modifier 25. Fix the modifier and resubmit.

### CO-11: Diagnosis is inconsistent with the procedure

The diagnosis code on the line does not support the procedure under the payer's policy. Review the chart with coding. If the documentation supports a different diagnosis, correct and resubmit; if it does not, the denial stands.

## Denials that need an appeal or a business decision

### CO-50: Not medically necessary

The payer decided the service was not medically necessary. Appeal with clinical documentation (visit notes, test results, the reason for the service). If the patient signed an Advance Beneficiary Notice or a waiver, the amount may be moved to the patient.

### CO-197: Precertification or authorization absent

The service needed prior authorization and none was on file. First check whether an authorization exists and was simply not attached; if so, resubmit with the authorization number. If no authorization was obtained, some payers accept a retro-authorization request within a short window; otherwise this is usually a write-off and a front-end process failure to report.

### CO-29: Time limit for filing has expired

The claim reached the payer after the timely filing limit. Appeal only with proof of timely filing, such as a clearinghouse acceptance report dated inside the limit. Without proof, write the balance off as a timely filing adjustment, which requires supervisor approval.

### CO-97: Payment included in another service

The service is bundled into another procedure paid on the same claim or same day. Check whether a modifier such as 59 or XU is supported by the documentation. If it is, resubmit with the modifier; if not, the bundling stands and the line is written off.

### CO-18: Exact duplicate claim or service

The payer already processed this service. Check the account for the original claim's payment before doing anything. Do not resubmit; if the original was denied, work that denial instead.

### CO-109: Claim not covered by this payer

The patient's coverage is with a different payer for this service or date. Verify eligibility, find the correct payer, and bill them. Medicaid managed care members are a common cause: the state plan denies with CO-109 and the managed care plan must be billed.

### CO-22: Care may be covered by another payer (coordination of benefits)

The payer believes another plan is primary. Confirm the coordination of benefits order with the patient, update the insurance on file, and bill the primary payer first.

### CO-B7: Provider not certified or eligible on the date of service

The rendering provider was not credentialed with the payer on the date of service. Send it to the credentialing team. If credentialing was approved with a retroactive effective date covering the service, resubmit; otherwise the balance cannot be billed to the patient.

### CO-242: Services not provided by network or primary care providers

The patient's plan requires in-network providers and our provider is out of network for that plan. Check the network status; if we are in network, appeal with the participation agreement.

### OA-23: Impact of prior payer adjudication

Used on secondary claims. The amount reflects what the primary payer paid or adjusted. Post it as a coordination of benefits adjustment; it is not a denial.
