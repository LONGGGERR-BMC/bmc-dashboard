/*
 * ultra_module_alpha.c - malloc leaf of the ultra complex leak demo.
 */
//lijielong_BMC_20261215 +, add multi-module ultra leak validation.

#include <stdlib.h>
#include <string.h>

void *UltraAlpha_LeafMalloc(size_t uiBytes)
{
    void *pBuffer = NULL;

    pBuffer = malloc(uiBytes);
    if (pBuffer != NULL)
    {
        memset(pBuffer, 0xa1, uiBytes);
    }
    return pBuffer;
}

void *UltraAlpha_Stage3(size_t uiBytes)
{
    return UltraAlpha_LeafMalloc(uiBytes);
}

void *UltraAlpha_Stage2(size_t uiBytes)
{
    return UltraAlpha_Stage3(uiBytes);
}

void *UltraAlpha_Entry(size_t uiBytes)
{
    return UltraAlpha_Stage2(uiBytes);
}
