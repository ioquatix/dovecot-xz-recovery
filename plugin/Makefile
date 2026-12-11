# Build the doveadm "xzfix vsize-reset" plugin against the installed Dovecot headers.
# The plugin must be rebuilt for every Dovecot version (doveadm checks DOVECOT_ABI_VERSION).
#
#   make                 # build lib10_doveadm_xzfix_plugin.so
#   sudo make install    # install into $(MODULEDIR)
#   sudo make uninstall

DOVECOT_INCDIR ?= /usr/include/dovecot
MODULEDIR ?= /usr/lib/dovecot/modules/doveadm
CC ?= cc
CFLAGS ?= -O2 -Wall -Wno-unused-parameter

PLUGIN = lib10_doveadm_xzfix_plugin.so

all: $(PLUGIN)

$(PLUGIN): doveadm_xzfix_plugin.c
	$(CC) $(CFLAGS) -fPIC -shared -DHAVE_CONFIG_H -I$(DOVECOT_INCDIR) -include config.h -o $@ $<

install: $(PLUGIN)
	install -m 755 $(PLUGIN) $(MODULEDIR)/

uninstall:
	rm -f $(MODULEDIR)/$(PLUGIN)

clean:
	rm -f $(PLUGIN)

.PHONY: all install uninstall clean
