/*
 * ultra_complex_leak.c - stronger mleak validation on the local host.
 *
 * This demo extends complex_leak with three independently loaded shared
 * modules and function-pointer routing. Each module has its own deep call
 * chain and allocator leaf:
 *
 *   alpha: malloc
 *   beta:  calloc + realloc
 *   gamma: posix_memalign
 *
 * The scheduler still leaks exactly one block per interval, 4096 bytes by
 * default. Noise workers allocate, realloc and free short lived blocks so
 * the live report must contain only the true leak leaves plus small stable
 * transient slots.
 *
 * Build:
 *   make ultra_app
 *
 * Run:
 *   LD_PRELOAD=./libmleak_host.so MLEAK_WEB=1 MLEAK_WEB_PORT=18089 \
 *   ./demo/ultra_complex_leak [interval_sec] [bytes]
 */
//lijielong_BMC_20261215 +, add dlopen multi-module ultra leak validation.

#define _GNU_SOURCE
#include <dlfcn.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "modules/ultra_module.h"

#define ULTRA_DEFAULT_INTERVAL_SEC   (300U)
#define ULTRA_DEFAULT_BYTES          (4096U)
#define ULTRA_MIN_INTERVAL_SEC       (1U)
#define ULTRA_MAX_LEAKS              (4096U)
#define ULTRA_MODULE_COUNT           (3U)
#define ULTRA_NOISE_SLOTS            (6U)
#define ULTRA_NOISE_MIN_BYTES        (64U)
#define ULTRA_NOISE_MAX_BYTES        (768U)
#define ULTRA_NOISE_INTERVAL_SEC     (1U)
#define ULTRA_HEARTBEAT_INTERVAL_SEC (10U)
#define ULTRA_PATH_MAX               (512U)
#define ULTRA_XOR_A                  (13U)
#define ULTRA_XOR_B                  (17U)
#define ULTRA_XOR_C                  (5U)
#define ULTRA_DEFAULT_MODULE_DIR     "build/host/modules"

/* Exported state keeps leaked pointers alive and visible to the tracker. */
void *g_apUltraLiveBlocks[ULTRA_MAX_LEAKS];
unsigned long g_ulUltraLiveCount = 0;
volatile sig_atomic_t g_iUltraStop = 0;
static uint32_t g_uiUltraSeed = 0x85ebca6bU;
static void *g_apUltraHandles[ULTRA_MODULE_COUNT];
static UltraModuleEntry g_apUltraEntries[ULTRA_MODULE_COUNT];

/******************************************************************************
 * Function    : Ultra_OnSignal
 * Description : Mark the process to stop on SIGINT or SIGTERM.
 * Parameters  : iSig [IN] Signal number, unused here.
 * Return      : None
 * Notes       : Only writes a sig_atomic_t flag.
 ******************************************************************************/
static void Ultra_OnSignal(int iSig)
{
    (void)iSig;
    g_iUltraStop = 1;
}

/******************************************************************************
 * Function    : Ultra_NextRandom
 * Description : Produce the next xorshift32 value.
 * Parameters  : None
 * Return      : Next pseudo random value.
 * Notes       : No heap allocation is used by the random generator.
 ******************************************************************************/
static uint32_t Ultra_NextRandom(void)
{
    uint32_t uiValue = g_uiUltraSeed;

    uiValue ^= uiValue << ULTRA_XOR_A;
    uiValue ^= uiValue >> ULTRA_XOR_B;
    uiValue ^= uiValue << ULTRA_XOR_C;
    g_uiUltraSeed = uiValue;
    return uiValue;
}

/******************************************************************************
 * Function    : Ultra_ModulePath
 * Description : Build the shared object path for one module.
 * Parameters  : pcDir      [IN]  Module directory.
 *              uiIndex    [IN]  Module index.
 *              pcBuffer   [OUT] Path buffer.
 *              uiBufSize  [IN]  Path buffer size in bytes.
 * Return      : None
 * Notes       : Uses snprintf with the full buffer size.
 ******************************************************************************/
static void Ultra_ModulePath(const char *pcDir, unsigned int uiIndex,
                             char *pcBuffer, size_t uiBufSize)
{
    static const char *apcNames[ULTRA_MODULE_COUNT] = {
        "libultra_module_alpha.so",
        "libultra_module_beta.so",
        "libultra_module_gamma.so"
    };

    (void)snprintf(pcBuffer, uiBufSize, "%s/%s", pcDir, apcNames[uiIndex]);
}

/******************************************************************************
 * Function    : Ultra_LoadModules
 * Description : Load all modules and resolve their entry symbols.
 * Parameters  : pcDir [IN] Module directory.
 * Return      : 0 on success, 1 on failure.
 * Notes       : Handles stay open for the process lifetime.
 ******************************************************************************/
static int Ultra_LoadModules(const char *pcDir)
{
    char acPath[ULTRA_PATH_MAX];
    static const char *apcSymbols[ULTRA_MODULE_COUNT] = {
        "UltraAlpha_Entry",
        "UltraBeta_Entry",
        "UltraGamma_Entry"
    };
    unsigned int uiIndex = 0;

    for (uiIndex = 0; uiIndex < ULTRA_MODULE_COUNT; uiIndex++)
    {
        memset(acPath, 0, sizeof(acPath));
        Ultra_ModulePath(pcDir, uiIndex, acPath, sizeof(acPath));

        g_apUltraHandles[uiIndex] = dlopen(acPath, RTLD_NOW | RTLD_LOCAL);
        if (g_apUltraHandles[uiIndex] == NULL)
        {
            fprintf(stderr, "[ultra] dlopen failed: %s\n", dlerror());
            return 1;
        }

        g_apUltraEntries[uiIndex] =
            (UltraModuleEntry)dlsym(g_apUltraHandles[uiIndex], apcSymbols[uiIndex]);
        if (g_apUltraEntries[uiIndex] == NULL)
        {
            fprintf(stderr, "[ultra] dlsym failed: %s\n", dlerror());
            return 1;
        }
    }
    return 0;
}

/******************************************************************************
 * Function    : Ultra_PipelineStage3
 * Description : Third main-binary stage before crossing into a module.
 * Parameters  : pEntry [IN]  Module entry function.
 *              uiBytes [IN] Bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Kept as an exported symbol for call-chain validation.
 ******************************************************************************/
void *Ultra_PipelineStage3(UltraModuleEntry pEntry, size_t uiBytes)
{
    return pEntry(uiBytes);
}

/******************************************************************************
 * Function    : Ultra_PipelineStage2
 * Description : Second main-binary stage before crossing into a module.
 * Parameters  : pEntry [IN]  Module entry function.
 *              uiBytes [IN] Bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Adds depth without allocating.
 ******************************************************************************/
void *Ultra_PipelineStage2(UltraModuleEntry pEntry, size_t uiBytes)
{
    return Ultra_PipelineStage3(pEntry, uiBytes);
}

/******************************************************************************
 * Function    : Ultra_PipelineStage1
 * Description : First main-binary stage before crossing into a module.
 * Parameters  : pEntry [IN]  Module entry function.
 *              uiBytes [IN] Bytes to leak.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Adds depth without allocating.
 ******************************************************************************/
void *Ultra_PipelineStage1(UltraModuleEntry pEntry, size_t uiBytes)
{
    return Ultra_PipelineStage2(pEntry, uiBytes);
}

/******************************************************************************
 * Function    : Ultra_RouteDispatch
 * Description : Select a module entry and allocate through the deep pipeline.
 * Parameters  : uiBytes  [IN]  Bytes to leak.
 *              puiRoute [OUT] Selected module index.
 * Return      : Allocated pointer, or NULL on failure.
 * Notes       : Uses a deterministic pseudo random route.
 ******************************************************************************/
void *Ultra_RouteDispatch(size_t uiBytes, unsigned int *puiRoute)
{
    unsigned int uiRoute = 0;

    uiRoute = (unsigned int)(Ultra_NextRandom() % ULTRA_MODULE_COUNT);
    if (puiRoute != NULL)
    {
        *puiRoute = uiRoute;
    }
    return Ultra_PipelineStage1(g_apUltraEntries[uiRoute], uiBytes);
}

/******************************************************************************
 * Function    : Ultra_KeepLeak
 * Description : Store a leaked block in the exported global table.
 * Parameters  : pBlock [IN] Block to keep alive.
 * Return      : 1 when stored, 0 when the table is full.
 * Notes       : The global table prevents compiler removal of malloc.
 ******************************************************************************/
static int Ultra_KeepLeak(void *pBlock)
{
    if (ULTRA_MAX_LEAKS <= g_ulUltraLiveCount)
    {
        return 0;
    }
    g_apUltraLiveBlocks[g_ulUltraLiveCount] = pBlock;
    g_ulUltraLiveCount++;
    return 1;
}

/******************************************************************************
 * Function    : Ultra_NoiseWorker
 * Description : Allocate, realloc and free short lived blocks in the background.
 * Parameters  : pArg [IN] Unused.
 * Return      : NULL when the process is stopping.
 * Notes       : Each slot is freed before replacement, so live count is stable.
 ******************************************************************************/
void *Ultra_NoiseWorker(void *pArg)
{
    void *apSlots[ULTRA_NOISE_SLOTS];
    unsigned int uiIndex = 0;
    size_t uiBytes = 0;
    unsigned int uiMode = 0;

    (void)pArg;
    memset(apSlots, 0, sizeof(apSlots));

    while (0 == g_iUltraStop)
    {
        uiIndex = (unsigned int)(Ultra_NextRandom() % ULTRA_NOISE_SLOTS);
        uiBytes = ULTRA_NOISE_MIN_BYTES +
                  (Ultra_NextRandom() %
                   (ULTRA_NOISE_MAX_BYTES - ULTRA_NOISE_MIN_BYTES + 1U));
        uiMode = (unsigned int)(Ultra_NextRandom() % 3U);

        free(apSlots[uiIndex]);
        apSlots[uiIndex] = NULL;

        if (0 == uiMode)
        {
            apSlots[uiIndex] = malloc(uiBytes);
        }
        else if (1 == uiMode)
        {
            apSlots[uiIndex] = calloc(1, uiBytes);
        }
        else
        {
            apSlots[uiIndex] = realloc(NULL, uiBytes);
        }

        if (apSlots[uiIndex] != NULL)
        {
            memset(apSlots[uiIndex], 0x77, uiBytes);
        }
        sleep(ULTRA_NOISE_INTERVAL_SEC);
    }

    for (uiIndex = 0; uiIndex < ULTRA_NOISE_SLOTS; uiIndex++)
    {
        free(apSlots[uiIndex]);
        apSlots[uiIndex] = NULL;
    }
    return NULL;
}

/******************************************************************************
 * Function    : Ultra_HeartbeatWorker
 * Description : Print the current leak count at a low rate.
 * Parameters  : pArg [IN] Unused.
 * Return      : NULL when the process is stopping.
 * Notes       : Uses stderr only.
 ******************************************************************************/
void *Ultra_HeartbeatWorker(void *pArg)
{
    (void)pArg;

    while (0 == g_iUltraStop)
    {
        fprintf(stderr, "[ultra] live=%lu\n", g_ulUltraLiveCount);
        sleep(ULTRA_HEARTBEAT_INTERVAL_SEC);
    }
    return NULL;
}

/******************************************************************************
 * Function    : Ultra_Scheduler
 * Description : Leak one block per interval through the dlopen module route.
 * Parameters  : uiIntervalSec [IN] Seconds between two leaked blocks.
 *              uiBytes       [IN] Bytes per leaked block.
 * Return      : 0 on success, 1 on allocation or storage failure.
 * Notes       : The scheduler itself does not call malloc directly.
 ******************************************************************************/
static int Ultra_Scheduler(unsigned int uiIntervalSec, size_t uiBytes)
{
    void *pBlock = NULL;
    unsigned int uiRoute = 0;

    while (0 == g_iUltraStop)
    {
        sleep(uiIntervalSec);
        if (0 != g_iUltraStop)
        {
            break;
        }

        pBlock = Ultra_RouteDispatch(uiBytes, &uiRoute);
        if (pBlock == NULL)
        {
            return 1;
        }
        if (0 == Ultra_KeepLeak(pBlock))
        {
            free(pBlock);
            return 1;
        }

        fprintf(stderr, "[ultra] leak #%lu size=%zu module=%u\n",
                g_ulUltraLiveCount, uiBytes, uiRoute);
    }
    return 0;
}

/******************************************************************************
 * Function    : main
 * Description : Load modules, start workers and run the scheduled leak loop.
 * Parameters  : iArgc   [IN] Number of command line arguments.
 *              apcArgv [IN] Optional interval seconds and bytes per leak.
 * Return      : 0 on clean stop, 1 on invalid input or setup failure.
 * Notes       : Defaults are 300 seconds and 4096 bytes.
 ******************************************************************************/
int main(int iArgc, char *apcArgv[])
{
    unsigned int uiIntervalSec = ULTRA_DEFAULT_INTERVAL_SEC;
    size_t uiBytes = ULTRA_DEFAULT_BYTES;
    const char *pcModuleDir = NULL;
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
    if ((ULTRA_MIN_INTERVAL_SEC > uiIntervalSec) || (0 == uiBytes))
    {
        fprintf(stderr, "usage: %s [interval_sec>=1] [bytes>0]\n", apcArgv[0]);
        return 1;
    }

    setvbuf(stdout, NULL, _IONBF, 0);
    setvbuf(stderr, NULL, _IONBF, 0);
    (void)signal(SIGINT, Ultra_OnSignal);
    (void)signal(SIGTERM, Ultra_OnSignal);

    pcModuleDir = getenv("ULTRA_MODULE_DIR");
    if ((pcModuleDir == NULL) || (0 == pcModuleDir[0]))
    {
        pcModuleDir = ULTRA_DEFAULT_MODULE_DIR;
    }

    if (0 != Ultra_LoadModules(pcModuleDir))
    {
        return 1;
    }

    g_uiUltraSeed = (uint32_t)time(NULL) ^ 0x85ebca6bU;
    (void)pthread_create(&tNoise, NULL, Ultra_NoiseWorker, NULL);
    (void)pthread_create(&tHeartbeat, NULL, Ultra_HeartbeatWorker, NULL);

    fprintf(stderr, "[ultra] start interval=%us bytes=%zu modules=%s\n",
            uiIntervalSec, uiBytes, pcModuleDir);

    iResult = Ultra_Scheduler(uiIntervalSec, uiBytes);

    g_iUltraStop = 1;
    (void)pthread_join(tNoise, NULL);
    (void)pthread_join(tHeartbeat, NULL);
    return iResult;
}
