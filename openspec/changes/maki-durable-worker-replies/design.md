## Delivery

The worker’s existing outcome row carries its next report time and the coordinator turn assigned to report it. The gateway checks pending reports independently of the personal activity timer. It uses the normal turn claim to reserve a batch. A resume checks the exact durable reply before retrying an interrupted turn. Reports are short, tool-free summary turns. Their input is drawn from the recorded worker results.

Only new outcomes owed to the resident coordinator are queued. Scheduled commitments keep their existing reporting path. A busy or paused coordinator leaves results pending. Retry failed or interrupted reporting with bounded backoff while preserving the result in Work.
