# Makefile of the mleak heap leak tracking library.
#
# Host build:
#   make
#
# Cross build for the BMC target, use the toolchain of the platform:
#   make CC=arm-soft-linux-gnueabi-gcc
#lijielong_BMC_20261210 M, fix the cross toolchain example, the G5DCT-10U16
# BMC (AST2600) uses the armel soft-float toolchain, not gnueabihf.
#
# All generated files stay below BUILD_DIR so the source tree remains clean.
# A separate cross-build can use, for example:
#   make BUILD_DIR=build/arm CC=arm-soft-linux-gnueabi-gcc
#
# The library is a debug tool, it is not part of the firmware build.
#lijielong_BMC_20261209 +, add build rules of the mleak library.

# GNU make already defines CC=cc, so ?= would keep that unexpected default.
CC       = gcc
AR       = ar
CFLAGS   ?= -O2 -g -Wall -Wextra -fPIC
# The library defines the heap functions itself, the builtins must stay off so
# the compiler can not turn an allocation into a call to the library itself.
# override is intentional: even a command-line CFLAGS=... must retain these
# guards, otherwise compiler transformations can corrupt allocator tracking.
override CFLAGS += -fPIC -fno-builtin-malloc -fno-builtin-calloc -fno-builtin-realloc -fno-builtin-free
LDFLAGS  ?=
LDLIBS   ?= -ldl -lpthread

BUILD_DIR ?= build/host
OBJ_DIR   = $(BUILD_DIR)/obj
BIN_DIR   = $(BUILD_DIR)/bin
LIB_DIR   = $(BUILD_DIR)/lib
MOD_DIR   = $(BUILD_DIR)/modules

LIB_SO   = $(LIB_DIR)/libmleak.so
LIB_A    = $(LIB_DIR)/libmleak.a
DEMO     = $(BIN_DIR)/mleak_demo
LEAKY_APP = $(BIN_DIR)/leaky_app
STRESS_APP = $(BIN_DIR)/leaky_stress
#lijielong_BMC_20261209 +, add web monitor test program.
WEB_APP  = $(BIN_DIR)/web_app
#lijielong_BMC_20261210 +, add endless slow leak demo program.
FOREVER_APP = $(BIN_DIR)/leaky_forever
#lijielong_BMC_20261214 +, add the complex multi-layer leak demo.
COMPLEX_APP = $(BIN_DIR)/complex_leak
#lijielong_BMC_20261215 +, add the dlopen multi-module ultra leak demo.
ULTRA_APP = $(BIN_DIR)/ultra_complex_leak
ULTRA_MODULES = $(MOD_DIR)/libultra_module_alpha.so \
                $(MOD_DIR)/libultra_module_beta.so \
                $(MOD_DIR)/libultra_module_gamma.so
#lijielong_BMC_20261209 M, add mleak_web.o to the library objects.
LIB_OBJS = $(OBJ_DIR)/mleak.o $(OBJ_DIR)/mleak_web.o

#lijielong_BMC_20261209 M, add mleak_internal.h to the dependencies.
.PHONY: all clean ultra_app ultra_modules complex_app review_regression

#lijielong_BMC_20261209 M, add web app to the build and clean targets.
#lijielong_BMC_20261210 M, add the endless leak demo to the build target.
all: $(LIB_SO) $(LIB_A) $(DEMO) $(LEAKY_APP) $(STRESS_APP) $(WEB_APP) $(FOREVER_APP) $(COMPLEX_APP) $(ULTRA_APP) $(ULTRA_MODULES)

$(BUILD_DIR) $(OBJ_DIR) $(BIN_DIR) $(LIB_DIR) $(MOD_DIR):
	mkdir -p $@

#lijielong_BMC_20261209 M, add mleak_internal.h to the dependencies.
$(OBJ_DIR)/mleak.o: mleak.c mleak.h mleak_internal.h | $(OBJ_DIR)
	$(CC) $(CFLAGS) -c -o $@ mleak.c

#lijielong_BMC_20261209 +, add the object rule of the web monitor.
$(OBJ_DIR)/mleak_web.o: mleak_web.c mleak_internal.h | $(OBJ_DIR)
	$(CC) $(CFLAGS) -c -o $@ mleak_web.c

$(LIB_SO): $(LIB_OBJS) | $(LIB_DIR)
	$(CC) $(LDFLAGS) -shared -o $@ $(LIB_OBJS) $(LDLIBS)

$(LIB_A): $(LIB_OBJS) | $(LIB_DIR)
	$(AR) rcs $@ $(LIB_OBJS)

# The demo calls the report interface of the library directly.
$(DEMO): demo/mleak_demo.c $(LIB_A) mleak.h | $(BIN_DIR)
	$(CC) $(CFLAGS) -I. -o $@ demo/mleak_demo.c $(LIB_A) $(LDLIBS) -rdynamic

# The leaky app has no dependency on the library, it is used to test the
# preload mode.
$(LEAKY_APP): demo/leaky_app.c | $(BIN_DIR)
	$(CC) $(CFLAGS) -o $@ demo/leaky_app.c -rdynamic

# The stress app covers threads, lists and the mmap path, it tests the
# preload mode and the static link mode as well.
$(STRESS_APP): demo/leaky_stress.c | $(BIN_DIR)
	$(CC) $(CFLAGS) -o $@ demo/leaky_stress.c -lpthread -rdynamic

# The web app drives the web monitor tests and the self check, it must stay
# unlinked from the library and resolves the internal interface with dlsym,
# so LD_PRELOAD provides the only library instance.
#lijielong_BMC_20261209 M, link the web monitor test program without the library.
$(WEB_APP): demo/web_app.c | $(BIN_DIR)
	$(CC) $(CFLAGS) -I. -o $@ demo/web_app.c -ldl -lpthread

# The endless leak demo has no dependency on the library, it is a preload
# mode demo that drives the live numbers and the RSS trend on the page.
#lijielong_BMC_20261210 +, add the build rule of the endless leak demo.
$(FOREVER_APP): demo/leaky_forever.c | $(BIN_DIR)
	$(CC) $(CFLAGS) -o $@ demo/leaky_forever.c -rdynamic

#lijielong_BMC_20261214 +, build the complex multi-layer leak demo.
$(COMPLEX_APP): demo/complex_leak.c | $(BIN_DIR)
	$(CC) $(CFLAGS) -O0 -g -fno-inline -fno-optimize-sibling-calls -o $@ demo/complex_leak.c -lpthread -rdynamic

#lijielong_BMC_20261215 +, build the dlopen multi-module ultra leak demo.
ULTRA_CFLAGS = -O0 -g -Wall -Wextra -fno-inline -fno-optimize-sibling-calls
$(ULTRA_APP): demo/ultra_complex_leak.c demo/modules/ultra_module.h | $(BIN_DIR)
	$(CC) $(ULTRA_CFLAGS) -o $@ demo/ultra_complex_leak.c -ldl -lpthread -rdynamic

$(MOD_DIR)/libultra_module_alpha.so: demo/modules/ultra_module_alpha.c demo/modules/ultra_module.h | $(MOD_DIR)
	$(CC) $(ULTRA_CFLAGS) -fPIC -shared -o $@ demo/modules/ultra_module_alpha.c

$(MOD_DIR)/libultra_module_beta.so: demo/modules/ultra_module_beta.c demo/modules/ultra_module.h | $(MOD_DIR)
	$(CC) $(ULTRA_CFLAGS) -fPIC -shared -o $@ demo/modules/ultra_module_beta.c

$(MOD_DIR)/libultra_module_gamma.so: demo/modules/ultra_module_gamma.c demo/modules/ultra_module.h | $(MOD_DIR)
	$(CC) $(ULTRA_CFLAGS) -fPIC -shared -o $@ demo/modules/ultra_module_gamma.c

ultra_app: $(ULTRA_APP)
ultra_modules: $(ULTRA_MODULES)
complex_app: $(COMPLEX_APP)
review_regression: all
	./run_review_regression.sh

# All generated files are below BUILD_DIR. The old root-level artifacts are
# removed too, so an existing dirty checkout becomes clean after one call.
clean:
	rm -rf $(BUILD_DIR)
	rm -rf build/bin build/lib build/modules build/obj
	rm -f mleak.o mleak_web.o libmleak.so libmleak.a libmleak_host.so leak_probe.so
	rm -f demo/mleak_demo demo/leaky_app demo/leaky_stress demo/web_app
	rm -f demo/leaky_forever demo/complex_leak demo/ultra_complex_leak
	rm -f demo/modules/libultra_module_alpha.so demo/modules/libultra_module_beta.so demo/modules/libultra_module_gamma.so
	rm -f demo/*.log
