/*
 * complex_leak.c - deliberately complex leak demo for validating mleak.
 *
 * Default behavior: one 4096 byte block is leaked every 300 seconds.
 * The allocated pointer is kept in a global table, so the compiler cannot
 * remove the allocation. The call chain is intentionally deep and noisy:
 *
 *   LeakScheduler -> LeakRoute_Dispatch -> LeakPath_Alpha/Beta/Gamma
 *                -> stage functions -> leaf allocator -> malloc
 *
 * Two helper threads allocate short lived blocks. Those blocks are freed,
 * so they should not appear in the final live-block report. This makes the
 * web view useful for checking whether mleak points at the real leaking
 * leaf function instead of the transient workload.
 *
 * Build:
 *   make complex_app
 *
 * Run with the local mleak library:
 *   LD_PRELOAD=./libmleak.so MLEAK_WEB=1 MLEAK_WEB_ADDR=127.0.0.1 \
 *   MLEAK_WEB_PORT=18085 ./demo/complex_leak
 *
 * For a fast smoke test only:
 *   LD_PRELOAD=./libmleak.so MLEAK_WEB=1 MLEAK_WEB_ADDR=127.0.0.1 \
 *   MLEAK_WEB_PORT=18085 ./demo/complex_leak 5 4096
 */
//lijielong_BMC_20261214 +, add a complex multi-layer leak demo.

#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>

#define COMPLEX_LEAK_DEFAULT_INTERVAL_SEC (300U)
#define COMPLEX_LEAK_DEFAULT_BYTES        (4096U)
#define COMPLEX_LEAK_MIN_INTERVAL_SEC     (1U)
#define COMPLEX_LEAK_MAX_BLOCKS           (4096U)
#define COMPLEX_TRANSIENT_MIN_BYTES       (64U)
#define COMPLEX_TRANSIENT_MAX_BYTES       (512U)
#define COMPLEX_NOISE_INTERVAL_SEC        (1U)
#define COMPLEX_HEARTBEAT_INTERVAL_SEC    (10U)
#define COMPLEX_XOR_SHIFT_A               (13U)
#define COMPLEX_XOR_SHIFT_B               (17U)
#define COMPLEX_XOR_SHIFT_C               (5U)
#define COMPLEX_PATH_COUNT                (3U)

/* Exported on purpose: dladdr() can resolve these names in the web report. */
void *g_apComplexLiveBlocks[COMPLEX_LEAK_MAX_BLOCKS];
unsigned long g_ulComplexLiveCount = 0;
volatile sig_atomic_t g_iComplexStop = 0;
static uint32_t g_uiComplexSeed = 0x9e3779b9U;

/******************************************************************************
 * Function    : Complex_OnSignal
 * Description : Mark the process to stop on SIGINT or SIGTERM.
 * Parameters  : iSig [IN] Signal number, unused here.
 * Return      : None
 * Notes       : Only writes a sig_atomic_t flag, safe in a signal context.
 ******************************************************************************/
static void Complex_OnSignal(int iSig)
{
    (void)iSig;
    g_iComplexStop = 1;
}

/******************************************************************************
 * Function    : Complex_NextRandom
 * Description : Produce the next pseudo random value with xorshift32.
 * Parameters  : None
 * Return      : Next pseudo random value.
 * Notes       : No malloc is used, so the random path itself stays quiet.
 ******************************************************************************/
static uint32_t Complex_NextRandom(void)
{
    uint32_t uiValue = g_uiComplexSeed;

    uiValue ^= uiValue << COMPLEX_XOR_SHIFT_A;
    uiValue ^= uiValue >> COMPLEX_XOR_SHIFT_B;
    uiValue ^= uiValue << COMPLEX_XOR_SHIFT_C;
    g_uiComplexSeed = uiValue;
    return uiValue;
}

/******************************************************************************
 * Function    : Complex_LeakLeaf_Alpha
 * Description : Allocate the leaked block through the Alpha leaf path.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : The malloc caller shown by mleak should be this function.
 ******************************************************************************/
void *Complex_LeakLeaf_Alpha(size_t uiBytes)
{
    return malloc(uiBytes);
}

/******************************************************************************
 * Function    : Complex_LeakLeaf_Beta
 * Description : Allocate the leaked block through the Beta leaf path.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : The malloc caller shown by mleak should be this function.
 ******************************************************************************/
void *Complex_LeakLeaf_Beta(size_t uiBytes)
{
    void *pBuffer = NULL;

    pBuffer = malloc(uiBytes);
    if (pBuffer != NULL)
    {
        memset(pBuffer, 0x5a, uiBytes);
    }
    return pBuffer;
}

/******************************************************************************
 * Function    : Complex_LeakLeaf_Gamma
 * Description : Allocate the leaked block through the Gamma leaf path.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : The malloc caller shown by mleak should be this function.
 ******************************************************************************/
void *Complex_LeakLeaf_Gamma(size_t uiBytes)
{
    void *pBuffer = NULL;
    size_t uiIndex = 0;

    pBuffer = malloc(uiBytes);
    if (pBuffer != NULL)
    {
        for (uiIndex = 0; uiIndex < uiBytes; uiIndex += 16)
        {
            ((unsigned char *)pBuffer)[uiIndex] = (unsigned char)(uiIndex & 0xffU);
        }
    }
    return pBuffer;
}

/******************************************************************************
 * Function    : Complex_AlphaStage3
 * Description : Third Alpha stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Kept as a separate exported symbol for call-chain validation.
 ******************************************************************************/
void *Complex_AlphaStage3(size_t uiBytes)
{
    return Complex_LeakLeaf_Alpha(uiBytes);
}

/******************************************************************************
 * Function    : Complex_BetaStage3
 * Description : Third Beta stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Kept as a separate exported symbol for call-chain validation.
 ******************************************************************************/
void *Complex_BetaStage3(size_t uiBytes)
{
    return Complex_LeakLeaf_Beta(uiBytes);
}

/******************************************************************************
 * Function    : Complex_GammaStage3
 * Description : Third Gamma stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Kept as a separate exported symbol for call-chain validation.
 ******************************************************************************/
void *Complex_GammaStage3(size_t uiBytes)
{
    return Complex_LeakLeaf_Gamma(uiBytes);
}

/******************************************************************************
 * Function    : Complex_AlphaStage2
 * Description : Second Alpha stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Adds depth without allocating.
 ******************************************************************************/
void *Complex_AlphaStage2(size_t uiBytes)
{
    return Complex_AlphaStage3(uiBytes);
}

/******************************************************************************
 * Function    : Complex_BetaStage2
 * Description : Second Beta stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Adds depth without allocating.
 ******************************************************************************/
void *Complex_BetaStage2(size_t uiBytes)
{
    return Complex_BetaStage3(uiBytes);
}

/******************************************************************************
 * Function    : Complex_GammaStage2
 * Description : Second Gamma stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Adds depth without allocating.
 ******************************************************************************/
void *Complex_GammaStage2(size_t uiBytes)
{
    return Complex_GammaStage3(uiBytes);
}

/******************************************************************************
 * Function    : Complex_PathAlpha
 * Description : First Alpha stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Adds depth without allocating.
 ******************************************************************************/
void *Complex_PathAlpha(size_t uiBytes)
{
    return Complex_AlphaStage2(uiBytes);
}

/******************************************************************************
 * Function    : Complex_PathBeta
 * Description : First Beta stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Adds depth without allocating.
 ******************************************************************************/
void *Complex_PathBeta(size_t uiBytes)
{
    return Complex_BetaStage2(uiBytes);
}

/******************************************************************************
 * Function    : Complex_PathGamma
 * Description : First Gamma stage before the allocation leaf.
 * Parameters  : uiBytes [IN] Number of bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Adds depth without allocating.
 ******************************************************************************/
void *Complex_PathGamma(size_t uiBytes)
{
    return Complex_GammaStage2(uiBytes);
}

/******************************************************************************
 * Function    : Complex_RouteDispatch
 * Description : Select one leak path and allocate through it.
 * Parameters  : uiBytes   [IN]  Number of bytes to leak.
 *              puiRoute  [OUT] Selected route number, may be NULL.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Uses a deterministic pseudo random route to vary the caller.
 ******************************************************************************/
void *Complex_RouteDispatch(size_t uiBytes, unsigned int *puiRoute)
{
    uint32_t uiRoute = 0;

    uiRoute = Complex_NextRandom() % COMPLEX_PATH_COUNT;
    if (puiRoute != NULL)
    {
        *puiRoute = (unsigned int)uiRoute;
    }
    if (0 == uiRoute)
    {
        return Complex_PathAlpha(uiBytes);
    }
    if (1 == uiRoute)
    {
        return Complex_PathBeta(uiBytes);
    }
    return Complex_PathGamma(uiBytes);
}

/******************************************************************************
 * Function    : Complex_KeepLeak
 * Description : Store a leaked block in the global table.
 * Parameters  : pBlock [IN] Block to keep alive.
 * Return      : 1 when stored, 0 when the table is full.
 * Notes       : The global table prevents the compiler from removing malloc.
 ******************************************************************************/
static int Complex_KeepLeak(void *pBlock)
{
    if (COMPLEX_LEAK_MAX_BLOCKS <= g_ulComplexLiveCount)
    {
        return 0;
    }
    g_apComplexLiveBlocks[g_ulComplexLiveCount] = pBlock;
    g_ulComplexLiveCount++;
    return 1;
}

/******************************************************************************
 * Function    : Complex_TransientWorker
 * Description : Allocate and free short lived blocks in the background.
 * Parameters  : pArg [IN] Unused.
 * Return      : NULL when the stop flag is set.
 * Notes       : These allocations should disappear from the live report.
 ******************************************************************************/
void *Complex_TransientWorker(void *pArg)
{
    uint32_t uiIndex = 0;
    size_t uiBytes = 0;
    void *apBuffers[4] = {NULL, NULL, NULL, NULL};

    (void)pArg;
    while (0 == g_iComplexStop)
    {
        uiIndex = Complex_NextRandom() % 4U;
        uiBytes = COMPLEX_TRANSIENT_MIN_BYTES +
                  (Complex_NextRandom() % (COMPLEX_TRANSIENT_MAX_BYTES -
                                           COMPLEX_TRANSIENT_MIN_BYTES + 1U));

        /* Free the old block in this slot before replacing it. */
        free(apBuffers[uiIndex]);
        apBuffers[uiIndex] = NULL;

        apBuffers[uiIndex] = malloc(uiBytes);
        if (apBuffers[uiIndex] != NULL)
        {
            memset(apBuffers[uiIndex], 0x11, uiBytes);
        }

        sleep(COMPLEX_NOISE_INTERVAL_SEC);
    }

    for (uiIndex = 0; uiIndex < 4U; uiIndex++)
    {
        free(apBuffers[uiIndex]);
        apBuffers[uiIndex] = NULL;
    }
    return NULL;
}

/******************************************************************************
 * Function    : Complex_HeartbeatWorker
 * Description : Print the current leak count at a low rate.
 * Parameters  : pArg [IN] Unused.
 * Return      : NULL when the stop flag is set.
 * Notes       : Uses stderr only, so stdout buffering does not create blocks.
 ******************************************************************************/
void *Complex_HeartbeatWorker(void *pArg)
{
    (void)pArg;

    while (0 == g_iComplexStop)
    {
        fprintf(stderr, "[complex_leak] live=%lu\n", g_ulComplexLiveCount);
        sleep(COMPLEX_HEARTBEAT_INTERVAL_SEC);
    }
    return NULL;
}

/******************************************************************************
 * Function    : Complex_LeakScheduler
 * Description : Leak one block per interval through the deep random path.
 * Parameters  : uiIntervalSec [IN] Seconds between two leaked blocks.
 *              uiBytes       [IN] Bytes per leaked block.
 * Return      : 0 on success, 1 when allocation or storage fails.
 * Notes       : The scheduler itself does not call malloc directly.
 ******************************************************************************/
static int Complex_LeakScheduler(unsigned int uiIntervalSec, size_t uiBytes)
{
    void *pBlock = NULL;
    unsigned int uiRoute = 0;

    while (0 == g_iComplexStop)
    {
        sleep(uiIntervalSec);
        if (0 != g_iComplexStop)
        {
            break;
        }

        pBlock = Complex_RouteDispatch(uiBytes, &uiRoute);
        if (pBlock == NULL)
        {
            return 1;
        }
        if (0 == Complex_KeepLeak(pBlock))
        {
            free(pBlock);
            return 1;
        }

        fprintf(stderr, "[complex_leak] leak #%lu size=%zu route=%u\n",
                g_ulComplexLiveCount, uiBytes, uiRoute);
    }
    return 0;
}

/******************************************************************************
 * Function    : main
 * Description : Start helper threads and the scheduled leak loop.
 * Parameters  : iArgc   [IN] Number of command line arguments.
 *              apcArgv [IN] Optional interval seconds and bytes per leak.
 * Return      : 0 on clean stop, 1 on invalid input or allocation failure.
 * Notes       : Defaults are 300 seconds and 4096 bytes.
 ******************************************************************************/
int main(int iArgc, char *apcArgv[])
{
    unsigned int uiIntervalSec = COMPLEX_LEAK_DEFAULT_INTERVAL_SEC;
    size_t uiBytes = COMPLEX_LEAK_DEFAULT_BYTES;
    pthread_t tNoise = 0;
    pthread_t tHeartbeat = 0;
    int iResult = 0;

    if (1 < iArgc)
    {
        uiIntervalSec = (unsigned int)strtoul(apcArgv[1], NULL, 10);
    }
    if (2 < iArgc)
    {
        uiBytes = (size_t)strtoul(apcArgv[2], NULL, 10);
    }
    if ((COMPLEX_LEAK_MIN_INTERVAL_SEC > uiIntervalSec) || (0 == uiBytes))
    {
        fprintf(stderr, "usage: %s [interval_sec>=1] [bytes>0]\n", apcArgv[0]);
        return 1;
    }

    setvbuf(stdout, NULL, _IONBF, 0);
    setvbuf(stderr, NULL, _IONBF, 0);
    (void)signal(SIGINT, Complex_OnSignal);
    (void)signal(SIGTERM, Complex_OnSignal);

    g_uiComplexSeed = (uint32_t)time(NULL) ^ 0x9e3779b9U;
    (void)pthread_create(&tNoise, NULL, Complex_TransientWorker, NULL);
    (void)pthread_create(&tHeartbeat, NULL, Complex_HeartbeatWorker, NULL);

    fprintf(stderr, "[complex_leak] start interval=%us bytes=%zu\n",
            uiIntervalSec, uiBytes);

    iResult = Complex_LeakScheduler(uiIntervalSec, uiBytes);

    g_iComplexStop = 1;
    (void)pthread_join(tNoise, NULL);
    (void)pthread_join(tHeartbeat, NULL);
    return iResult;
}
