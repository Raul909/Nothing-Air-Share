package com.nothing.airshare

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LinkTest {
    private var elapsed = 1_000_000L
    private var uptime = 500_000L
    private val beat = Heartbeat({ elapsed }, { uptime })

    private fun awake(ms: Long) { elapsed += ms; uptime += ms }
    private fun asleep(ms: Long) { elapsed += ms }

    @Test fun quietLinkIsPingedAfterTheLimit() {
        awake(15_000)
        assertEquals(5_000L, beat.due(20_000))
        awake(5_000)
        assertEquals(Heartbeat.PING, beat.due(20_000))
        beat.heard()
        assertEquals(20_000L, beat.due(20_000))
    }

    @Test fun timeAsleepCountsAsQuiet() {
        asleep(300_000)
        assertEquals(Heartbeat.PING, beat.due(200_000))
    }

    @Test fun unansweredPingMeansTheLinkIsDead() {
        assertTrue(beat.expectAnswer(30_000))
        assertFalse(beat.expectAnswer(30_000))  // one ping at a time
        awake(29_000)
        assertEquals(1_000L, beat.due(20_000))
        awake(1_000)
        assertEquals(Heartbeat.DEAD, beat.due(20_000))
    }

    @Test fun sleepingDoesNotUseUpTheTimeToAnswer() {
        beat.expectAnswer(30_000)
        asleep(3_600_000)
        assertEquals(30_000L, beat.due(20_000))
    }

    @Test fun anythingFromTheMacCountsAsAnAnswer() {
        beat.expectAnswer(30_000)
        awake(10_000)
        beat.heard()
        assertEquals(20_000L, beat.due(20_000))
        assertTrue(beat.expectAnswer(30_000))
    }

    @Test fun pickingThePhoneUpShortensTheWaitButNeverExtendsIt() {
        beat.expectAnswer(30_000)
        beat.expectAnswer(8_000)
        assertEquals(8_000L, beat.due(20_000))
        beat.expectAnswer(30_000)
        assertEquals(8_000L, beat.due(20_000))
    }

    @Test fun retriesSlowDownAndMoreSoWithTheScreenOff() {
        val b = Backoff()
        val active = List(7) { b.nextDelay(idle = false, penalised = false) }
        assertEquals(listOf(1_000L, 2_000L, 4_000L, 8_000L, 16_000L, 30_000L, 30_000L), active)
        val idle = List(5) { b.nextDelay(idle = true, penalised = false) }
        assertEquals(listOf(30_000L, 60_000L, 120_000L, 240_000L, 300_000L), idle)
        assertEquals(30_000L, b.nextDelay(idle = false, penalised = false))  // screen on again
        b.reset()
        assertEquals(1_000L, b.nextDelay(idle = false, penalised = false))
    }

    @Test fun aWrongPinIsNotRetriedQuickly() {
        val b = Backoff()
        assertTrue(List(12) { b.nextDelay(idle = false, penalised = true) }.all { it in 30_000L..300_000L })
    }
}
