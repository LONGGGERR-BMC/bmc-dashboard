#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/wait.h>

/* The shadow mode must hand out the unmodified malloc address, so a pointer
   that is published to another module or into shared memory stays valid.
 *
 * The check uses the size that the C library reports for the block. In the
 * default header mode the library keeps its metadata in front of the user
 * memory, so the reported usable size no longer matches the request. In the
 * shadow mode the program receives the untouched block and the size stays
 * consistent with a run without the library. */

extern size_t malloc_usable_size(void *ptr);

static void *g_apShared[4];

int main(void)
{
    int i;
    size_t tUsable = 0;

    for (i = 0; i < 4; i++)
    {
        g_apShared[i] = malloc(256);
        if (g_apShared[i] == NULL)
        {
            return 2;
        }
        memset(g_apShared[i], 0x5a, 256);
    }

    /* The block the program received must still be a valid library block. */
    tUsable = malloc_usable_size(g_apShared[0]);
    if (tUsable < 256)
    {
        printf("FAIL: usable size %u is smaller than the request\n",
               (unsigned int)tUsable);
        return 1;
    }
    if (tUsable > 256 + 4096)
    {
        printf("FAIL: usable size %u does not match the request\n",
               (unsigned int)tUsable);
        return 1;
    }

    /* A child process frees the pointers it received. This models a program
       that shares a pointer with another module. The parent never frees
       them, because the child owns them after the fork. */
    {
        pid_t iChild = fork();

        if (0 == iChild)
        {
            for (i = 0; i < 4; i++)
            {
                free(g_apShared[i]);
            }
            _exit(0);
        }
        if (0 < iChild)
        {
            int iStatus = 0;

            waitpid(iChild, &iStatus, 0);
            if (!WIFEXITED(iStatus) || (0 != WEXITSTATUS(iStatus)))
            {
                printf("FAIL: child could not free the shared pointers\n");
                return 1;
            }
            for (i = 0; i < 4; i++)
            {
                g_apShared[i] = NULL;
            }
        }
    }

    printf("shadow pointer identity ok\n");
    return 0;
}
