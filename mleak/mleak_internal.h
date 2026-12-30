/*
 * mleak_internal.h - internal interface between the tracking core and the
 * optional web monitor of the mleak library.
 *
 * mleak.c implements the read only statistics and the live block walker,
 * mleak_web.c implements the HTTP server and consumes both. This header is
 * not part of the public interface of the library.
 */
//lijielong_BMC_20261209 +, add internal interface for the web monitor.

#ifndef MLEAK_INTERNAL_H
#define MLEAK_INTERNAL_H

#include <stddef.h>
#include <time.h>

#ifdef __cplusplus
extern "C" {
#endif

/* One live block as reported to the walker callback or a snapshot. */
typedef struct MleakBlockInfo
{
    void *pBase;       /* Native allocation address, including alignment slack. */
    void *pUserPtr;    /* Address given to the program. */
    size_t uiUserSize; /* Requested size in bytes. */
    void *pCallerAddr; /* Caller address captured at original allocation. */
    time_t tAllocTime; /* Wall clock when the original allocation happened. */
    void *pLastReallocAddr; /* Caller captured at the last realloc, NULL if none. */
    time_t tLastReallocTime; /* Wall clock of the last successful realloc. */
    unsigned int uiReallocCount; /* Successful reallocs since original allocation. */
    long lTid; /* Original allocation thread id. */
    char acThread[32]; /* Original allocation thread name or tid fallback. */
    long lLastReallocTid; /* Thread id of the last successful realloc. */
    char acLastReallocThread[32]; /* Last realloc thread name or tid fallback. */
} MleakBlockInfo;

/* A consistent copy of live-block metadata. */
typedef struct MleakBlockSnapshot
{
    size_t uiTotalRows;
    size_t uiShownRows;
    int iTruncated;
    MleakBlockInfo *ptInfos;
} MleakBlockSnapshot;

/* Walk callback: return 1 to keep walking, 0 to stop the walk early. */
typedef int (*MleakWalkFn)(const MleakBlockInfo *ptInfo, void *pArg);

/******************************************************************************
 * Function    : mleak_get_stats
 * Description : Read the current live statistics of the tracker.
 * Parameters  : puiLiveBlocks [OUT] Receives the number of live blocks.
 *               puiLiveBytes  [OUT] Receives the sum of the live block sizes.
 *               puiUntracked  [OUT] Receives the number of allocations that
 *               could not be tracked.
 * Return      : 0 on success, -1 when any output pointer is NULL.
 * Notes       : Takes the tracker lock briefly, does not allocate memory.
 ******************************************************************************/
int mleak_get_stats(size_t *puiLiveBlocks, size_t *puiLiveBytes, size_t *puiUntracked);

/******************************************************************************
 * Function    : mleak_walk_live_blocks
 * Description : Report live blocks to a callback, at most uiMaxRows rows,
 *               together with the total number of live blocks.
 * Parameters  : pfnWalk      [IN] Callback invoked for every reported row.
 *               pArg         [IN] Argument passed through to the callback.
 *               uiMaxRows    [IN] Upper limit of reported rows.
 *               puiTotalRows [OUT] Receives the total number of live blocks.
 * Return      : Number of rows actually reported to the callback.
 * Notes       : Holds the tracker lock for the whole walk, so the callback
 *               runs under the lock and must not call tracked allocation
 *               interfaces or block for long. A callback returning 0 stops
 *               the walk early, the remaining blocks stay uncounted.
 ******************************************************************************/
size_t mleak_walk_live_blocks(MleakWalkFn pfnWalk, void *pArg, size_t uiMaxRows,
                              size_t *puiTotalRows);

/******************************************************************************
 * Function    : mleak_snapshot_live_blocks
 * Description : Copy metadata for at most uiMaxRows live blocks under one
 *               tracker-lock acquisition.
 * Parameters  : uiMaxRows [IN] Upper limit of copied rows.
 *               ptSnapshot [OUT] Receives total/shown/truncated and rows.
 * Return      : 0 on success, -1 when an argument is invalid or memory is
 *               not available.
 * Notes       : The caller owns ptInfos and must call mleak_free_block_snapshot.
 *               The snapshot is suitable for JSON rendering and socket sends
 *               after the tracker lock has been released.
 ******************************************************************************/
int mleak_snapshot_live_blocks(size_t uiMaxRows, MleakBlockSnapshot *ptSnapshot);
//lijielong_BMC_P0_20261226 +, limit memory held by a single manual snapshot.
#define MLEAK_FULL_LIMIT 65536U
int mleak_try_full_snapshot(MleakBlockSnapshot *ptSnapshot);


/******************************************************************************
 * Function    : mleak_free_block_snapshot
 * Description : Release memory owned by a snapshot returned by
 *               mleak_snapshot_live_blocks.
 * Parameters  : ptSnapshot [IN/OUT] Snapshot to clear.
 * Return      : None
 * Notes       : Uses the untracked real allocator, so it is safe from web
 *               threads that have disabled their own tracking.
 ******************************************************************************/
void mleak_free_block_snapshot(MleakBlockSnapshot *ptSnapshot);

/******************************************************************************
 * Function    : mleak_set_thread_untracked
 * Description : Switch tracking of the allocations made by the calling thread.
 * Parameters  : iUntracked [IN] Nonzero stops tracking in this thread, zero
 *               restores the normal tracking.
 * Return      : None
 * Notes       : Thread local state, the calling thread only. Used by the web
 *               monitor thread so its own allocations never enter the report.
 ******************************************************************************/
void mleak_set_thread_untracked(int iUntracked);

/******************************************************************************
 * Function    : mleak_log_line
 * Description : Write one ready made line through the library output.
 * Parameters  : pcText [IN] Complete line including the newline.
 * Return      : None
 * Notes       : Bridge for mleak_web.c, the text goes to stderr or to the
 *               MLEAK_LOG file like every library message.
 ******************************************************************************/
void mleak_log_line(const char *pcText);

/******************************************************************************
 * Function    : mleak_get_symbol
 * Description : Resolve the function name and the module of an address.
 * Parameters  : pAddr       [IN] Address to resolve.
 *               pcSymbol    [OUT] Buffer that receives the function name.
 *               uiSymbolLen [IN] Size of the symbol buffer.
 *               pcModule    [OUT] Buffer that receives the module path.
 *               uiModuleLen [IN] Size of the module buffer.
 *               puiOffset   [OUT] Receives the offset of the address inside
 *               the module, the value addr2line expects for PIE modules.
 * Return      : None
 * Notes       : Shared with the web monitor so the block list shows the same
 *               names as the leak report. dladdr needs -rdynamic on the main
 *               program for the symbols of the program itself.
 ******************************************************************************/
void mleak_get_symbol(const void *pAddr, char *pcSymbol, size_t uiSymbolLen,
                      char *pcModule, size_t uiModuleLen, size_t *puiOffset);

/******************************************************************************
 * Function    : mleak_web_start
 * Description : Start the listener thread of the web monitor.
 * Parameters  : pcAddr [IN] Address to bind, for example "127.0.0.1".
 *               uiPort [IN] TCP port to listen on.
 * Return      : 0 on success, -1 when the listener cannot be created.
 * Notes       : Implemented in mleak_web.c. Returns immediately, the listener
 *               keeps running for the rest of the process and failures are
 *               reported through the library output.
 ******************************************************************************/
int mleak_web_start(const char *pcAddr, unsigned int uiPort);

/******************************************************************************
 * Function    : mleak_web_fork_prepare
 * Description : Acquire the Web-side lock before fork.
 * Parameters  : None
 * Return      : None
 * Notes       : Called by the tracker's pthread_atfork prepare handler after
 *               the tracker lock is held. This prevents the child from inheriting
 *               a locked history mutex.
 ******************************************************************************/
void mleak_web_fork_prepare(void);

/******************************************************************************
 * Function    : mleak_web_fork_parent
 * Description : Release Web state in the parent after fork.
 * Parameters  : None
 * Return      : None
 * Notes       : Async-signal-safe and only unlocks state.
 ******************************************************************************/
void mleak_web_fork_parent(void);

/******************************************************************************
 * Function    : mleak_web_fork_child
 * Description : Reset Web state in the child without creating threads.
 * Parameters  : None
 * Return      : None
 * Notes       : Async-signal-safe. It unlocks state, closes the inherited
 *               listener and marks a restart as pending. Thread creation is
 *               performed only after real fork returns to the caller context.
 ******************************************************************************/
void mleak_web_fork_child(void);

/******************************************************************************
 * Function    : mleak_web_restart_after_fork
 * Description : Restart Web threads in a forked child after fork returns.
 * Parameters  : None
 * Return      : 0 when no restart was pending or startup succeeded; -1 when a
 *               pending restart could not start.
 * Notes       : Must be called only in the child after real fork has returned,
 *               never from the pthread_atfork child handler.
 ******************************************************************************/
int mleak_web_restart_after_fork(void);

#ifdef __cplusplus
}
#endif

#endif /* MLEAK_INTERNAL_H */
