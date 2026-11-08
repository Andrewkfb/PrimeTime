package com.andrewkfb.primetime.core

import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

data class DemandPlan(val first: LibraryItem, val remaining: List<LibraryItem>, val autoPlay: String) {
    companion object {
        private fun media(item: LibraryItem) = item.kind in listOf("movie", "episode", "video")
        fun make(context: Detail, parent: Detail?, settings: TVSettings, shuffled: Boolean = false,
                 shuffle: (List<LibraryItem>) -> List<LibraryItem> = { it.shuffled() }): DemandPlan? {
            val selected = context.item
            val container = !media(selected)
            val matchingParent = parent?.takeIf { it.children.any { child -> child.id == selected.id && child.kind == selected.kind } }
            val owner = if (container) context else matchingParent
            val collection = owner?.item?.kind in listOf("primeCollection", "jellyfinCollection")
            val browseOnly = collection && owner?.nextItemID == null
            var items = (if (container) context.children else matchingParent?.children ?: context.siblings ?: listOf(selected))
                .filter { it.playable && media(it) }
            if (browseOnly && !shuffled) {
                if (container) return null
                items = listOf(selected).filter { it.playable }
            } else if (!shuffled && !collection && selected.kind in listOf("series", "episode")) {
                val season = if (container) (items.firstOrNull { it.id == context.nextItemID } ?: items.firstOrNull())?.seasonNumber else selected.seasonNumber
                items = items.filter { it.seasonNumber == season }
            }
            items = items.distinctBy { "${it.kind}:${it.id}" }
            if (shuffled) items = shuffle(items)
            val first = if (shuffled) items.firstOrNull() else if (container) items.firstOrNull { it.id == context.nextItemID } ?: items.firstOrNull() else selected.takeIf { it.playable }
            first ?: return null
            return DemandPlan(first, items.dropWhile { it.id != first.id || it.kind != first.kind }.drop(1), owner?.autoPlay ?: context.autoPlay ?: settings.autoPlay)
        }
    }
}

/** A navigation change also invalidates non-cooperative transports that finish after cancellation. */
class DemandRequests {
    private var generation = 0
    fun invalidate() { generation++ }
    data class Resolved(val plan: DemandPlan, val detail: Detail)
    suspend fun resolve(selected: LibraryItem, client: APIClient, settings: TVSettings, parent: Detail?, shuffled: Boolean): Resolved? {
        val token = ++generation
        val context = client.detail(selected)
        currentCoroutineContext().ensureActive()
        if (token != generation) return null
        val plan = checkNotNull(DemandPlan.make(context, parent, settings, shuffled)) { "No playable items." }
        val detail = if (plan.first.id == context.item.id && plan.first.kind == context.item.kind) context else client.detail(plan.first)
        currentCoroutineContext().ensureActive()
        if (token != generation) return null
        check(!detail.streamURL.isNullOrBlank()) { "This item cannot direct-play." }
        return Resolved(plan, detail)
    }
}
