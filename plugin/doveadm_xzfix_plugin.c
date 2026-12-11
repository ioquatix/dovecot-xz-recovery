/* Copyright (c) Dovecot authors (portions derived from src/doveadm/doveadm-mail-mailbox-cache.c)
   Copyright (c) 2026, Samuel Williams
   Licensed under the GNU Lesser General Public License v2.1, see COPYING.LGPL.

   doveadm plugin providing:

     doveadm xzfix vsize-reset [-u <user>|-A] <search query>

   For every matching message it
     1. calls mail_set_cache_corrupted(MAIL_FETCH_VIRTUAL_SIZE), which is what
        Dovecot itself does when it detects a wrong size: it zeroes the per-message
        "vsize" index extension so the virtual size is recomputed on next access;
     2. drops the message's cache record pointer (same as "mailbox cache remove"),
        so no cached data derived from the old, unreadable xz bytes survives.

   Needed after re-compressing xz mdbox records to gzip: messages that Dovecot 2.4
   previously served as raw xz bytes have a "vsize" computed from that garbage, and
   since it is smaller than the real message Dovecot never flags it as corrupt, so
   IMAP would serve the message truncated at the stale size.

   Modelled on src/doveadm/doveadm-mail-mailbox-cache.c (Dovecot 2.4.5). */

#include "lib.h"
#include "module-dir.h"
#include "mail-index-private.h"
#include "mail-cache-private.h"
#include "mail-storage-private.h"
#include "doveadm-print.h"
#include "doveadm-mail-iter.h"
#include "doveadm-mailbox-list-iter.h"
#include "doveadm-mail.h"
#include "doveadm-cmd.h"

const char *doveadm_xzfix_plugin_version = DOVECOT_ABI_VERSION;

void doveadm_xzfix_plugin_init(struct module *module);
void doveadm_xzfix_plugin_deinit(void);

static int cmd_xzfix_vsize_reset_box(struct doveadm_mail_cmd_context *ctx,
				     const struct mailbox_info *info)
{
	struct doveadm_mail_iter *iter;
	struct mailbox *box;
	struct mail *mail;
	void *empty = NULL;
	int count = 0;

	int ret = doveadm_mail_iter_init(ctx, info, ctx->search_args,
					 0, NULL, 0, &iter);
	if (ret <= 0)
		return ret;

	box = doveadm_mail_iter_get_mailbox(iter);

	struct mail_index_transaction *t =
		mail_index_transaction_begin(box->view,
					     MAIL_INDEX_TRANSACTION_FLAG_EXTERNAL);
	struct mail_cache_view *view =
		mail_cache_view_open(box->cache, box->view);

	while (doveadm_mail_iter_next(iter, &mail)) {
		count++;
		doveadm_print(mailbox_get_vname(box));
		doveadm_print(dec2str(mail->uid));
		/* resets the vsize extension (in the iterator's transaction) */
		mail_set_cache_corrupted(mail, MAIL_FETCH_VIRTUAL_SIZE,
			"xzfix: stored sizes reset after xz->gzip recompression");
		/* drop cache pointer */
		mail_index_update_ext(t, mail->seq, view->cache->ext_id,
				      &empty, NULL);
		doveadm_print("reset");
	}

	ret = 0;
	if (mail_index_transaction_commit(&t) < 0) {
		e_error(ctx->cctx->event,
			"mail_index_transaction_commit() failed: %s",
			mailbox_get_last_internal_error(box, NULL));
		doveadm_mail_failed_mailbox(ctx, box);
		ret = -1;
	} else {
		mail_cache_expunge_count(view->cache, count);
	}
	mail_cache_view_close(&view);

	/* commits the mailbox transaction holding the vsize resets */
	if (doveadm_mail_iter_deinit(&iter) < 0)
		ret = -1;
	return ret;
}

static int cmd_xzfix_vsize_reset_run(struct doveadm_mail_cmd_context *ctx,
				     struct mail_user *user)
{
	const enum mailbox_list_iter_flags iter_flags =
		MAILBOX_LIST_ITER_NO_AUTO_BOXES |
		MAILBOX_LIST_ITER_RETURN_NO_FLAGS;
	struct doveadm_mailbox_list_iter *iter;
	const struct mailbox_info *info;
	int ret = 0;

	iter = doveadm_mailbox_list_iter_init(ctx, user, ctx->search_args,
					      iter_flags);
	while ((info = doveadm_mailbox_list_iter_next(iter)) != NULL) T_BEGIN {
		if (cmd_xzfix_vsize_reset_box(ctx, info) < 0)
			ret = -1;
	} T_END;
	if (doveadm_mailbox_list_iter_deinit(&iter) < 0)
		ret = -1;
	return ret;
}

static void cmd_xzfix_vsize_reset_init(struct doveadm_mail_cmd_context *ctx)
{
	const char *const *query;

	if (!doveadm_cmd_param_array(ctx->cctx, "query", &query))
		doveadm_mail_help_name("xzfix vsize-reset");

	doveadm_print_header_simple("mailbox");
	doveadm_print_header_simple("uid");
	doveadm_print_header_simple("result");

	ctx->search_args = doveadm_mail_build_search_args(query);
}

static struct doveadm_mail_cmd_context *cmd_xzfix_vsize_reset_alloc(void)
{
	struct doveadm_mail_cmd_context *ctx =
		doveadm_mail_cmd_alloc(struct doveadm_mail_cmd_context);
	ctx->v.init = cmd_xzfix_vsize_reset_init;
	ctx->v.run = cmd_xzfix_vsize_reset_run;
	doveadm_print_init(DOVEADM_PRINT_TYPE_TABLE);
	return ctx;
}

static struct doveadm_cmd_ver2 doveadm_cmd_xzfix_vsize_reset = {
	.name = "xzfix vsize-reset",
	.mail_cmd = cmd_xzfix_vsize_reset_alloc,
	.usage = DOVEADM_CMD_MAIL_USAGE_PREFIX"<search string>",
DOVEADM_CMD_PARAMS_START
DOVEADM_CMD_MAIL_COMMON
DOVEADM_CMD_PARAM('\0', "query", CMD_PARAM_ARRAY, CMD_PARAM_FLAG_POSITIONAL)
DOVEADM_CMD_PARAMS_END
};

void doveadm_xzfix_plugin_init(struct module *module ATTR_UNUSED)
{
	doveadm_cmd_register_ver2(&doveadm_cmd_xzfix_vsize_reset);
}

void doveadm_xzfix_plugin_deinit(void)
{
}
