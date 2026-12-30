/*
 * ultra_module_beta.c - calloc/realloc leaf of the ultra complex leak demo.
 */
//lijielong_BMC_20261215 +, add multi-module ultra leak validation.

#include <stdlib.h>
#include <string.h>

void *UltraBeta_LeafRealloc(size_t uiBytes)
{
    void *pBuffer = NULL;

    pBuffer = calloc(1, uiBytes);
    if (pBuffer == NULL)
    {
        return NULL;
    }

    pBuffer = realloc(pBuffer, uiBytes);
    if (pBuffer != NULL)
    {
        memset(pBuffer, 0xb2, uiBytes);
    }
    return pBuffer;
}

void *UltraBeta_Stage3(size_t uiBytes)
{
    return UltraBeta_LeafRealloc(uiBytes);
}

void *UltraBeta_Stage2(size_t uiBytes)
{
    return UltraBeta_Stage3(uiBytes);
}

void *UltraBeta_Entry(size_t uiBytes)
{
    return UltraBeta_Stage2(uiBytes);
}
