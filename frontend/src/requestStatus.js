/** A failed attempt whose request was answered by a later one did not fail for the person who sent it. */
export const servedLater = (r) => r.status_code >= 400 && !!r.retried_on

/** What happened, in words. The answer keeps the name of the model asked for, so naming it again
    ("claude was down, claude answered") would say nothing. */
export const servedNote = (t, r) => (r.retried_on === r.model
  ? t('req.servedNextTry')
  : t('req.servedByStandIn', { model: r.retried_on }))
