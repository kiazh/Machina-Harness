## Decision

The resident goal row owns a durable dispatch timestamp for each activation. A database claim serializes admission and gives an activated goal one unattended attempt. A paused goal can be reactivated to explicitly request another attempt. The existing worker ledger records execution and results. Admission failure or interruption does not automatically replay work that may already have produced a side effect.

The heartbeat launches a bounded worker under the existing broker's Ask cap. The front door remains available for chat while the worker runs. The profile stores a heartbeat opt-in independent of personal life. Sensor and connector observations remain evidence and do not authorize a worker run.

Personal cycles can consider three projects. The first two reflect engagement and recency. The third rotates through the remaining active projects using the count of saved cycles. This gives less-visited projects a chance to come back into view without expanding the prompt or creating a second activity scheduler.
