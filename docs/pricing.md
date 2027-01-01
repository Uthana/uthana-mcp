# How Uthana bills each operation

See [uthana.com/pricing](https://uthana.com/pricing) for current rates. The web app, API and MCP use the same rates. Uthana charges no extra fee for MCP access, API calls or agent tokens. Your assistant provider may charge separately.

## Charged operations

| Operation | MCP tool | What is measured |
| --- | --- | --- |
| Motion editing | `edit_motion` | Each saved edit, including saves with warnings |
| Text-to-Motion 3.0, Lite and Mini | `generate_motion` | Seconds of generated motion |
| Text-to-Motion 2.0 | `generate_motion_v2` | Seconds of generated motion |
| Video-to-Motion 2.0, 2.1 and 3.0 | `generate_motion_from_video` | Seconds of generated motion |
| Image-to-Pose 1.0 | `generate_pose_from_image` | One charge per successful pose |
| Locomotion 1.0 | `generate_locomotion` | Seconds of generated motion, based on the number of strides |
| Stitching and looping 2.0 | `stitch`, `create_looped_motion` | Seconds of the new motion, including transition frames |
| Mirroring | `mirror_motion` | Seconds of the new motion, the same length as the source |
| Auto-rigging | `upload_character` when Uthana auto-rigs a mesh that has no rig (`auto_rig=true`) | One charge per auto-rig. Choosing `rerig_target` adds no extra charge. |
| Character generation | `create_character_from_image`, `create_character_from_prompt` | One charge per finished character |
| Library search | `copy_best_library_motion` | Seconds of the copied clip, even for a weak match |

For motions billed by the second, Uthana uses the actual duration. For example, a four-second Text-to-Motion 3.0 request can produce 97 frames at 24 frames per second. That’s about 4.04 billable seconds.

Use `estimate_model_cost` with the selected model and its supported duration. Text-to-Motion 3.0 supports 4–10 seconds and defaults to 4. Lite and Mini support 5–10 seconds and default to 5. Uthana raises shorter Lite and Mini requests to 5 seconds. If the estimate is unavailable, check the rate before starting work.

A failed generation incurs no charge. A new generation that succeeds incurs a charge even if you reuse the same prompt.

## Free operations

- Reading your account, balance and allowances (`get_usage`), listing and searching your own characters and motions (`list_characters`, `list_motions`), reading motion details and job status.
- Cost estimates (`estimate_model_cost`). An estimate never starts work.
- Previews (`get_preview`, `get_preview_frame`).
- Trimming a motion (`trim_motion`) and registering a GLTF you edited yourself (`save_motion`).
- Uploading an already-rigged character (`upload_character`), including converting its skeleton with `rerig_target`.
- Exporting a motion you own to an accessible character (`download_motion`) is free on pay-as-you-go accounts. On subscription plans, the first export of each motion and character pair counts toward the monthly download allowance.
- Getting a fresh link to an export, or fetching an export that was already made (`get_artifact_download`, `get_request_status`). This reuses the existing file. It does not export or charge again.

Text-to-character previews (`preview_character_from_prompt`) have no published price of their own; the character is charged when you finish it with `create_character_from_prompt`.

## Account types

- **Pay-as-you-go accounts** (all new accounts, and every account created since subscriptions ended in August 2026) pay from one USD balance shared by the web app, API and MCP. Free and paid credits use the same rates. Exports are unlimited.
- **Older subscription plans** are not charged per operation. They keep their monthly download allowance, counted in seconds of motion exported. Exporting a motion again on a character it was already exported to does not count again. `get_usage` reports this allowance in seconds, separately from any USD balance, and `check_download_allowed` checks one motion and character before you export.
- **Enterprise and contract accounts** are billed under their agreement.

## Spending limits

Paid work uses your account balance. If your balance is too low, add credit in your account settings. Auto top-up is off unless you turn it on there, where you can also set its monthly limit. Because a job is charged when it finishes, jobs that finish close together can briefly leave your balance below zero; that amount comes out of your next credit.

A budget you give your assistant applies to its decisions. Uthana does not enforce a limit per request or conversation. Ask your assistant to estimate first and stop if the estimate exceeds your limit or the price is unknown.

## Estimates and actual charges

`estimate_model_cost` multiplies the current rate by the quantity you give it. It is an estimate, not a charge. After work finishes, the MCP reports a charge only when it has billing evidence. Otherwise it reports the cost as unmeasured, and your account's transaction history in the Uthana app shows the exact amount.

If you run out of credit, add credit in your account settings and ask your assistant to continue the same task. It should not switch to a cheaper model, buy credit, or start the work again without asking you.
