# Rodin image to GLB

Use [rodin_client.py](rodin_client.py) only when the user explicitly selects
Rodin. It is a standalone Python 3.11+ adapter for one source asset at a time.
Run from the verified AutoTA product root. A skills-only copy may lack the
adapter. The Meshy, Tencent and Tripo paths keep their existing behavior.

## Before sending anything

1. Agree on the image, upload rights, provider terms, model, cost, output
   location and audit plan. The complete PNG or JPEG (including metadata)
   goes to Hyper3D. Remove sensitive data first. This client limits inputs to
   16 MiB and outputs to 256 MiB.
2. Choose the credential. Use the user's designated UTF-8 file outside the
   repository with one API token. Never paste it into chat or command arguments.
   Omitting `--key-file` or providing a blank file selects the shared
   [public evaluation key](https://github.com/DeemosTech/rodin3d-skills/blob/main/skills/rodin3d-skill/SKILL.md#free-test-key)
   `vibecoding` at runtime. Use only non-sensitive test material. Usage and
   rate limits apply. A nonblank personal token takes precedence and can spend
   credits. An unreadable file stops the operation.
3. Run the read-only balance command in the chosen mode and show the result
   to the user. It checks authentication and balance only. It cannot guarantee
   tier access, remaining trial quota or the final charge.

```sh
python3 scripts/rodin_client.py balance
python3 scripts/rodin_client.py --key-file "$KEY_FILE" balance
```

## One approved task

This preset requests [Gen-2.5-Low](https://docs.hyper3d.ai/en/api-specification/rodin-gen2-5),
Raw mesh, low quality (60,000 target faces), PBR and GLB. Budget for
downstream optimization. The [published estimate](https://github.com/DeemosTech/rodin3d-skills/blob/main/skills/rodin3d-skill/SKILL.md)
is 0.5 credits. Verify current pricing and account access before proceeding.
The client compares the estimate with `--max-credits` and the current balance.
The provider receives no spending cap. Stop if pricing has changed or the
approved budget cannot cover the operation.

Obtain explicit approval for **one** upload, the selected mode and the credit
budget before running **one** command below. Supply an approved image and a
fresh absolute stage path under an existing private output root outside the
repository. The mode has to match even for evaluation.

```sh
python3 scripts/rodin_client.py generate --image "$IMAGE" --output "$STAGE" \
  --confirm-upload trial --max-credits 0.5 --acknowledge-billable

python3 scripts/rodin_client.py --key-file "$KEY_FILE" generate \
  --image "$IMAGE" --output "$STAGE" --confirm-upload personal \
  --max-credits 0.5 --acknowledge-billable
```

The stage records the attempt before submitting and the task ID once known.
The client keeps one credential, polls [job status](https://docs.hyper3d.ai/en/api-specification/check-status)
for up to 20 minutes and requests [download links](https://docs.hyper3d.ai/en/api-specification/download-results)
only after every job finishes. The signed GET uses no API credentials.
Keep task IDs, receipts and downloads private.

An interrupted submission may still incur a charge. Preserve the stage,
record any failure and check the provider's task history before considering
a new submission. The client cannot resume or cancel a task. It never retries
generation or changes credentials automatically. After a trial failure, a
personal key requires separate approval and a fresh stage.

## Handoff

Use only a completed `source.glb` with its `generation-receipt.json`. The
receipt includes input and output hashes, the requested settings, the task
ID, balance snapshots when available and the reported reservation if present.
Concurrent usage can change balances. A header and size check leaves the
asset at `prototype`. Pass the receipt as provenance in the
[handoff](../workflows/handoff-contract.md). Verify rights, actual geometry,
UVs, materials, visuals, export and target-engine behavior independently.

Run `python3 -m unittest discover -s tests -p test_rodin_client.py -v` for
offline transport tests. Verify live access and DCC acceptance separately.
