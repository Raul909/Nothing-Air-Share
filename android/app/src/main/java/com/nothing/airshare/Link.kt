package com.nothing.airshare

/**
 * When to ping the Mac and when to give up on it. (No Android classes in this
 * file, so it is covered by plain JVM unit tests.)
 *
 * Two clocks, because the phone sleeps: silence is measured in real time
 * ([elapsed]), but the wait for an answer only counts time awake ([uptime]) — an
 * answer can't be read while the phone is asleep.
 */
class Heartbeat(private val elapsed: () -> Long, private val uptime: () -> Long) {
    private var heardAt = elapsed()
    private var answerBy = 0L  // 0 = no ping is waiting for an answer

    /** Anything arrived from the Mac. */
    @Synchronized
    fun heard() {
        heardAt = elapsed()
        answerBy = 0L
    }

    /** Start waiting for an answer. False if a ping is already out: then the
     *  deadline can only move closer, and no second ping is needed. */
    @Synchronized
    fun expectAnswer(timeoutMs: Long): Boolean {
        val by = uptime() + timeoutMs
        val first = answerBy == 0L
        if (first || by < answerBy) answerBy = by
        return first
    }

    /** Milliseconds until something has to happen: [PING] = a ping is due now,
     *  [DEAD] = the last one went unanswered. */
    @Synchronized
    fun due(quietLimitMs: Long): Long {
        if (answerBy != 0L) return (answerBy - uptime()).let { if (it > 0) it else DEAD }
        return (heardAt + quietLimitMs - elapsed()).coerceAtLeast(PING)
    }

    companion object {
        const val PING = 0L
        const val DEAD = -1L
    }
}

/** How long to wait between attempts to reach the Mac. */
class Backoff {
    private var next = FIRST_MS

    fun reset() {
        next = FIRST_MS
    }

    /**
     * [penalised]: the Mac rejected our PIN or asked us to wait. [idle]: the screen
     * is off, so nobody is waiting — and the Mac knocks when it wants us back.
     */
    fun nextDelay(idle: Boolean, penalised: Boolean): Long {
        val cap = if (penalised || idle) IDLE_CAP_MS else ACTIVE_CAP_MS
        val delay = next.coerceAtMost(cap)
        next = (delay * 2).coerceAtMost(cap)
        return if (penalised) maxOf(delay, PENALTY_MS) else delay
    }

    companion object {
        const val FIRST_MS = 1_000L
        const val ACTIVE_CAP_MS = 30_000L
        const val IDLE_CAP_MS = 300_000L
        const val PENALTY_MS = 30_000L
    }
}
