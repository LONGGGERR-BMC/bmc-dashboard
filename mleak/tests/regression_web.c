#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "mleak_internal.h"

static volatile sig_atomic_t g_iStop = 0;
static void *g_apBlocks[8];

static int run_churn_server(unsigned int uiPort)
{
    unsigned int uiIndex = 0;
    unsigned int uiRound = 0;

    /* The LD_PRELOAD constructor has already started the monitor. */
    (void)uiPort;

    for (uiIndex = 0; uiIndex < sizeof(g_apBlocks) / sizeof(g_apBlocks[0]); uiIndex++)
    {
        g_apBlocks[uiIndex] = malloc(64 + uiIndex * 8);
    }

    /* Churn on the main thread so concurrent requests see moving metadata. */
    while (0 == g_iStop)
    {
        size_t uiSize = 32 + ((uiRound * 37) % 512);
        void *pPtr = malloc(uiSize);
        if (pPtr != NULL)
        {
            memset(pPtr, (int)(uiRound & 0xff), uiSize);
        }
        free(pPtr);
        uiRound++;
        usleep(1000);
    }

    for (uiIndex = 0; uiIndex < sizeof(g_apBlocks) / sizeof(g_apBlocks[0]); uiIndex++)
    {
        free(g_apBlocks[uiIndex]);
    }
    return 0;
}

static int run_fork_server(unsigned int uiPort, const char *pcPidFile)
{
    pid_t tChild = 0;

    /* The LD_PRELOAD constructor has already started the monitor. */
    (void)uiPort;

    tChild = fork();
    if (0 > tChild)
    {
        return 3;
    }
    if (0 == tChild)
    {
        /* Tell the test runner the exact child PID so cleanup never needs
           process-name matching. */
        if ((NULL != pcPidFile) && ('\0' != pcPidFile[0]))
        {
            FILE *pPidFile = fopen(pcPidFile, "w");
            if (NULL != pPidFile)
            {
                fprintf(pPidFile, "%ld\n", (long)getpid());
                fclose(pPidFile);
            }
        }

        /* The child is the daemon side that must still expose the monitor. */
        while (0 == g_iStop)
        {
            sleep(1);
        }
        return 0;
    }

    /* The parent leaves quickly, as a daemonize wrapper would. */
    sleep(1);
    return 0;
}

int main(int iArgc, char *apcArgv[])
{
    unsigned int uiPort = 0;
    const char *pcPidFile = NULL;

    if ((3 > iArgc) || (4 < iArgc))
    {
        fprintf(stderr, "usage: %s churn|fork <port> [pidfile]\n", apcArgv[0]);
        return 1;
    }
    if (4 == iArgc)
    {
        pcPidFile = apcArgv[3];
    }

    uiPort = (unsigned int)strtoul(apcArgv[2], NULL, 10);
    if (0 == strcmp(apcArgv[1], "churn"))
    {
        return run_churn_server(uiPort);
    }
    if (0 == strcmp(apcArgv[1], "fork"))
    {
        return run_fork_server(uiPort, pcPidFile);
    }

    fprintf(stderr, "unknown mode: %s\n", apcArgv[1]);
    return 1;
}
