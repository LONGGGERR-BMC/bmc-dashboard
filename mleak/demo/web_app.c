/*
 * web_app.c - test program for the web monitor of the mleak library.
 *
 * Without arguments the program runs a self check: three blocks of 100,
 * 200 and 300 bytes are kept alive and the internal stats interface and
 * the live block walker must report exactly those numbers.
 *
 * With a numeric argument the program keeps <N> blocks of 100 bytes alive,
 * prints the process id and every kept address to stderr and then sleeps,
 * so a test script can query the web monitor while the program runs.
 *
 * Both modes resolve the internal interface with dlsym(RTLD_DEFAULT) and
 * never link the library themselves, so the program must be started with
 * LD_PRELOAD=./libmleak.so and exactly one library instance exists.
 *
 * All output goes to stderr, which is unbuffered, so stdio never allocates
 * a buffer that would show up in the tracked numbers. The pointer table of
 * the server mode is a static array for the same reason.
 */
//lijielong_BMC_20261209 +, add web monitor test program.

/* RTLD_DEFAULT of dlsym is a GNU extension, the define must precede all
   includes or the header hides it. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "mleak.h"
#include "mleak_internal.h"

/* Size of one block kept alive by the server mode. */
#define WEB_APP_BLOCK_SIZE          (100)
/* Upper limit of the server mode, the pointer table is a static array. */
#define WEB_APP_BLOCK_MAX           (4096)
/* Sleep of the server mode loop in seconds, the loop must block, not spin. */
#define WEB_APP_SLEEP_SEC           (1)
/* Number of blocks of the self check. */
#define WEB_APP_SELFCHECK_BLOCKS    (3)
/* Sum of the self check block sizes: 100 + 200 + 300 bytes. */
#define WEB_APP_SELFCHECK_BYTES     (600)

/* One kept block of the server mode, static so it is never tracked. */
static char *g_apcBlocks[WEB_APP_BLOCK_MAX];

/* Counters collected by the walk callback of the self check. */
typedef struct WebAppWalkCounter
{
    size_t uiCount;
    size_t uiBytes;
} WebAppWalkCounter;

/* Signatures of the resolved internal interface. */
typedef int (*WebAppGetStatsFn)(size_t *puiLiveBlocks, size_t *puiLiveBytes,
                                size_t *puiUntracked);
typedef size_t (*WebAppWalkCallFn)(MleakWalkFn pfnWalk, void *pArg,
                                   size_t uiMaxRows, size_t *puiTotalRows);

/* Resolved interface pointers, the program never links the library itself. */
static WebAppGetStatsFn g_pfnGetStats = NULL;
static WebAppWalkCallFn g_pfnWalkCall = NULL;

/******************************************************************************
 * Function    : web_app_resolve_interfaces
 * Description : Look up the internal interface of the preloaded library.
 * Parameters  : None
 * Return      : 0 when both interfaces are found, -1 when the library is not
 *               loaded.
 * Notes       : dlsym must run after the library constructor, calling it from
 *               main is always late enough.
 ******************************************************************************/
static int web_app_resolve_interfaces(void)
{
    g_pfnGetStats = (WebAppGetStatsFn)dlsym(RTLD_DEFAULT, "mleak_get_stats");
    g_pfnWalkCall = (WebAppWalkCallFn)dlsym(RTLD_DEFAULT, "mleak_walk_live_blocks");
    if ((NULL == g_pfnGetStats) || (NULL == g_pfnWalkCall))
    {
        return -1;
    }

    return 0;
}

/******************************************************************************
 * Function    : web_app_count_walk
 * Description : Count the walked blocks and sum their sizes.
 * Parameters  : ptInfo [IN] Info of one live block.
 *               pArg   [IN] Pointer to the counter structure.
 * Return      : Always 1 to keep the walk going.
 * Notes       : Only used by the self check mode.
 ******************************************************************************/
static int web_app_count_walk(const MleakBlockInfo *ptInfo, void *pArg)
{
    WebAppWalkCounter *ptCounter = (WebAppWalkCounter *)pArg;

    ptCounter->uiCount++;
    ptCounter->uiBytes += ptInfo->uiUserSize;

    return 1;
}

/******************************************************************************
 * Function    : web_app_run_selfcheck
 * Description : Verify the internal stats and the live block walker against
 *               three known allocations.
 * Parameters  : None
 * Return      : 0 when the check passes, 1 on any mismatch.
 * Notes       : The check pins the exact live numbers, so it also proves that
 *               the library and this program do not pollute the statistics.
 ******************************************************************************/
static int web_app_run_selfcheck(void)
{
    WebAppWalkCounter tCounter;
    char *apcSelf[WEB_APP_SELFCHECK_BLOCKS];
    size_t uiBaseBlocks = 0;
    size_t uiBaseBytes = 0;
    size_t uiLiveBlocks = 0;
    size_t uiLiveBytes = 0;
    size_t uiUntracked = 0;
    size_t uiShownRows = 0;
    size_t uiTotalRows = 0;
    unsigned int uiIndex = 0;

    /* The process may already own blocks from the runtime itself, for
       example the error object of dlsym under LD_PRELOAD, so the check
       asserts the delta around the three allocations. */
    if (0 != web_app_resolve_interfaces())
    {
        fprintf(stderr, "selfcheck cannot find the library, run it with LD_PRELOAD\n");
        return 1;
    }
    if (0 != g_pfnGetStats(&uiBaseBlocks, &uiBaseBytes, &uiUntracked))
    {
        return 1;
    }

    for (uiIndex = 0; uiIndex < WEB_APP_SELFCHECK_BLOCKS; uiIndex++)
    {
        apcSelf[uiIndex] = (char *)malloc((size_t)(uiIndex + 1) * WEB_APP_BLOCK_SIZE);
        if (NULL == apcSelf[uiIndex])
        {
            return 1;
        }
    }

    if (0 != g_pfnGetStats(&uiLiveBlocks, &uiLiveBytes, &uiUntracked))
    {
        return 1;
    }
    if ((WEB_APP_SELFCHECK_BLOCKS != uiLiveBlocks - uiBaseBlocks) ||
        (WEB_APP_SELFCHECK_BYTES != uiLiveBytes - uiBaseBytes))
    {
        fprintf(stderr, "selfcheck stats mismatch: delta=%u/%u base=%u/%u\n",
                (unsigned int)(uiLiveBlocks - uiBaseBlocks),
                (unsigned int)(uiLiveBytes - uiBaseBytes),
                (unsigned int)uiBaseBlocks, (unsigned int)uiBaseBytes);
        return 1;
    }

    memset(&tCounter, 0, sizeof(tCounter));
    uiShownRows = g_pfnWalkCall(web_app_count_walk, &tCounter,
                                uiLiveBlocks, &uiTotalRows);
    if ((uiLiveBlocks != uiShownRows) ||
        (uiLiveBlocks != uiTotalRows) ||
        (uiLiveBlocks != tCounter.uiCount) ||
        (uiLiveBytes != tCounter.uiBytes))
    {
        fprintf(stderr, "selfcheck walk mismatch: shown=%u total=%u count=%u bytes=%u stats=%u/%u\n",
                (unsigned int)uiShownRows, (unsigned int)uiTotalRows,
                (unsigned int)tCounter.uiCount, (unsigned int)tCounter.uiBytes,
                (unsigned int)uiLiveBlocks, (unsigned int)uiLiveBytes);
        return 1;
    }

    fprintf(stderr, "selftest ok\n");

    return 0;
}

/******************************************************************************
 * Function    : web_app_run_server
 * Description : Keep a known number of blocks alive for the web monitor test.
 * Parameters  : pcCountText [IN] Decimal number of blocks to keep alive.
 * Return      : Never returns in normal operation, 1 when a block is lost.
 * Notes       : Prints the pid and every kept address once, then sleeps so
 *               the web monitor can be queried while the process runs.
 ******************************************************************************/
static int web_app_run_server(const char *pcCountText)
{
    size_t uiBaseBlocks = 0;
    size_t uiBaseBytes = 0;
    size_t uiUntracked = 0;
    unsigned int uiKept = 0;
    unsigned int uiIndex = 0;

    uiKept = (unsigned int)strtoul(pcCountText, NULL, 10);
    if (WEB_APP_BLOCK_MAX < uiKept)
    {
        uiKept = WEB_APP_BLOCK_MAX;
    }

    /* Baseline for the test scripts, the runtime owns blocks of its own.
       Without the preloaded library the baseline stays zero and the delta
       assertions of the test script fail later, the process itself runs on. */
    if (0 != web_app_resolve_interfaces())
    {
        fprintf(stderr, "web_app cannot find the library, the monitor stays off\n");
    }
    else if (0 != g_pfnGetStats(&uiBaseBlocks, &uiBaseBytes, &uiUntracked))
    {
        return 1;
    }
    fprintf(stderr, "base_blocks=%u base_bytes=%u\n",
            (unsigned int)uiBaseBlocks, (unsigned int)uiBaseBytes);

    for (uiIndex = 0; uiIndex < uiKept; uiIndex++)
    {
        g_apcBlocks[uiIndex] = (char *)malloc(WEB_APP_BLOCK_SIZE);
        if (NULL == g_apcBlocks[uiIndex])
        {
            return 1;
        }
    }

    fprintf(stderr, "web_app pid=%d kept=%u\n", (int)getpid(), uiKept);
    for (uiIndex = 0; uiIndex < uiKept; uiIndex++)
    {
        fprintf(stderr, "ptr=%p\n", (void *)g_apcBlocks[uiIndex]);
    }

    while (1)
    {
        sleep(WEB_APP_SLEEP_SEC);
    }

    return 0;
}

/******************************************************************************
 * Function    : main
 * Description : Dispatch between the self check and the server mode.
 * Parameters  : iArgc   [IN] Number of the command line arguments.
 *               apcArgv [IN] Argument strings, argv[1] selects server mode.
 * Return      : Exit code of the selected mode.
 * Notes       : Without arguments the self check runs.
 ******************************************************************************/
int main(int iArgc, char *apcArgv[])
{
    if (1 < iArgc)
    {
        return web_app_run_server(apcArgv[1]);
    }

    return web_app_run_selfcheck();
}
