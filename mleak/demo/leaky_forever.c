/*
 * leaky_forever.c - endless slow leak demo for the web monitor.
 *
 * The program allocates one small block every interval and never frees
 * it, so the live numbers and the RSS trend on the web monitor page
 * climb slowly while it runs. Start it with the preloaded library:
 *
 *   LD_PRELOAD=./libmleak.so MLEAK_WEB=1 ./demo/leaky_forever [interval_sec] [bytes]
 *
 * Defaults are one 256 byte block every 2 seconds. Small blocks mostly
 * move the live blocks and live bytes cards, a bigger per round size
 * (for example 65536) also moves the RSS trend line, because every leaked
 * block is written completely and the kernel maps all of its pages in.
 * Stop with Ctrl+C, the program then exits cleanly so the library prints
 * the live allocation report with every leaked block; add MLEAK_QUIET=1 to
 * skip that report when the leak list would be long.
 *
 * All output goes to stderr, which is unbuffered, so every round is
 * visible immediately.
 */
//lijielong_BMC_20261210 +, add endless slow leak demo program.

#define _GNU_SOURCE
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* Default pace: one 256 byte block every 2 seconds. */
#define LEAK_DEFAULT_INTERVAL_SEC   (2U)
#define LEAK_DEFAULT_BYTES          (256U)
/* Lowest accepted values, zero would spin or allocate nothing. */
#define LEAK_MIN_INTERVAL_SEC       (1U)

/* Stop flag for the signal handlers, sig_atomic_t keeps the write safe. */
static volatile sig_atomic_t g_iStop = 0;

/******************************************************************************
 * Function    : leaky_on_signal
 * Description : Mark the main loop to stop on SIGINT or SIGTERM.
 * Parameters  : iSig [IN] Signal number, unused here.
 * Return      : None
 * Notes       : Only writes a sig_atomic_t flag, safe in a signal context.
 ******************************************************************************/
static void leaky_on_signal(int iSig)
{
    (void)iSig;
    g_iStop = 1;
}

/******************************************************************************
 * Function    : main
 * Description : Leak one small block per interval until interrupted, then
 *               exit cleanly so the library prints its live report.
 * Parameters  : iArgc   [IN] Number of the command line arguments.
 *               apcArgv [IN] argv[1] interval seconds, argv[2] bytes per round.
 * Return      : 0 after a clean stop, 1 when an allocation fails.
 * Notes       : Every block is written completely, so the kernel maps all of
 *               its pages in and the RSS of the process grows with the
 *               leaked bytes.
 ******************************************************************************/
int main(int iArgc, char *apcArgv[])
{
    unsigned int uiIntervalSec = LEAK_DEFAULT_INTERVAL_SEC;
    size_t uiBytes = LEAK_DEFAULT_BYTES;
    unsigned long ulRound = 0;
    unsigned long ulTotalBytes = 0;
    void *pPtr = NULL;

    if (1 < iArgc)
    {
        uiIntervalSec = (unsigned int)strtoul(apcArgv[1], NULL, 10);
    }
    if (2 < iArgc)
    {
        uiBytes = (size_t)strtoul(apcArgv[2], NULL, 10);
    }
    if (LEAK_MIN_INTERVAL_SEC > uiIntervalSec)
    {
        uiIntervalSec = LEAK_MIN_INTERVAL_SEC;
    }
    if (0U == uiBytes)
    {
        uiBytes = LEAK_DEFAULT_BYTES;
    }

    signal(SIGINT, leaky_on_signal);
    signal(SIGTERM, leaky_on_signal);

    fprintf(stderr, "leaky_forever pid=%d interval=%us bytes=%u\n",
            (int)getpid(), uiIntervalSec, (unsigned int)uiBytes);

    while (0 == g_iStop)
    {
        pPtr = malloc(uiBytes);
        if (NULL == pPtr)
        {
            fprintf(stderr, "leaky_forever: malloc failed at round %lu\n", ulRound);
            return 1;
        }
        //lijielong_BMC_20261210 M>>, write the whole leaked block, so the RSS
        //of the process grows with the leaked bytes and the RSS trend of the
        //web monitor follows the leak.
        memset(pPtr, 1, uiBytes);
        //lijielong_BMC_20261210 M<<

        ulRound++;
        ulTotalBytes += uiBytes;
        fprintf(stderr, "leak round=%lu total=%lu bytes\n", ulRound, ulTotalBytes);

        /* Interrupted sleep returns early, the loop then sees the flag. */
        sleep(uiIntervalSec);
    }

    fprintf(stderr, "leaky_forever: stopped after %lu rounds, live report follows\n",
            ulRound);

    return 0;
}
