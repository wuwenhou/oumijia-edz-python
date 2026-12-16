# Production rollback

Nothing in this task changed the production container, image or database schema.

- **Heal supervisor rollback:** restore the previous `/home/oumijia/edz-tools/edz-heal.sh` from git history and/or `sudo systemctl disable --now edz-heal.timer`.
- **Un-admission rollback:** the download manager re-admits automatically when space allows; a manual re-admit is `UPDATE volume_plan SET admitted=1 WHERE chat_id=? AND group_name=?`.
- **Reservation prototype:** lives only in the repository; revert the commit to remove it. It is not deployed.
- **Runtime fix:** not deployed. When it is, rollback is restoring the previous runtime image (rollback containers RC17-RC26 and the saved images remain on the host) - requires a separate owner-approved restart.
