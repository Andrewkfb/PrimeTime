package com.andrewkfb.primetime.core

import kotlin.math.max

class Timeline(airings: List<Airing> = emptyList()) {
    var airings: List<Airing> = airings.sortedBy { it.startMs }; private set
    fun merge(more: List<Airing>) { airings = (airings + more).associateBy { it.id }.values.sortedBy { it.startMs } }
    fun at(time: Long) = airings.firstOrNull { time >= it.startMs && time < it.endMs }
    fun next(airing: Airing) = airings.firstOrNull { it.startMs >= airing.endMs }
    fun upcoming(time: Long) = airings.firstOrNull { it.endMs > time }
    fun queuedNext(airing: Airing): Airing? = next(airing)?.takeIf {
        !airing.isLive && !airing.isOffAir && it.startMs == airing.endMs && !it.isLive && !it.isOffAir && !it.streamURL.isNullOrBlank()
    }
}
object PlaybackRules {
    const val LIVE_TOLERANCE_MS = 3_000L
    fun seekTarget(requested: Long, earliest: Long, now: Long): Long {
        val target = requested.coerceAtLeast(earliest).coerceAtMost(now)
        return if (now - target <= LIVE_TOLERANCE_MS) now else target
    }
    fun step(current: Int, direction: Int, numbers: List<Int>): Int? {
        val sorted = numbers.distinct().sorted()
        if (sorted.isEmpty()) return null
        val index = sorted.indexOf(current)
        if (index >= 0) return sorted[(index + (if (direction > 0) 1 else -1) + sorted.size) % sorted.size]
        return if (direction > 0) sorted.firstOrNull { it > current } ?: sorted.first() else sorted.lastOrNull { it < current } ?: sorted.last()
    }
    fun number(digits: String): Int? = digits.toIntOrNull()?.takeIf { it in 1..999 && it.toString() == digits }
    fun repeatFallback(airing: Airing, position: Long) = airing.loop == true && position < airing.endMs
}
class WatchedTracker {
    private val fromStart = mutableSetOf<Int>()
    fun began(airing: Airing, at: Long) { if (airing.completeProgram && at - airing.startMs in 0..60_000) fromStart += airing.id }
    fun startOver(airing: Airing) { if (airing.completeProgram) fromStart += airing.id }
    fun isWatching(airing: Airing) = airing.id in fromStart
    fun finished(airing: Airing) = fromStart.remove(airing.id)
    fun reset() = fromStart.clear()
}
/** Uses monotonic elapsed playback, so media wraps and long pauses do not consume the scheduled gap. */
class FallbackClock(var position: Long) {
    fun advance(elapsed: Long, playing: Boolean): Long { if (playing) position += max(0, elapsed); return position }
}
