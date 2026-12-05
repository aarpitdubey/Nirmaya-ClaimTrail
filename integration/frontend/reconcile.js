// Claim Reconciliation tab. The HMS server (backend/reconcile.py) runs ClaimTrail for us (fetch, AI read, rules),
// then writes the results into the HMS database only when we press "Post".
const $ = (id) => document.getElementById(id);
const RESULT = { PAID_FULL: 'Paid in full', FAIR_CUT: 'Fair cut', UNFAIR_CUT: 'Unfair cut', NO_LETTER: 'No letter read',
  IN_HMS: 'Already settled in HMS' };
let rows = [];
let ticked = new Set();   // claim ids the person wants to post

// Rows that can be posted and have no warning start ticked; rows with a warning must be ticked by hand.
const resetTicks = () => { ticked = new Set(rows.filter((x) => x.postable && !x.flags).map((x) => x.claim_id)); };

function showLog(lines) {
  $('log').hidden = !lines || !lines.length;
  $('log').textContent = (lines || []).join('\n');
}

function showUnmatched(list) {
  $('unmatched-box').hidden = !list || !list.length;
  $('unmatched').innerHTML = (list || []).map((u) => `<tr><td>${esc(u.file)}</td><td>${esc(u.patient_name)}</td><td>${esc(u.claim_no || '-')}</td>
    <td class="num">${rs(u.billed)}</td><td class="num">${rs(u.paid)}</td><td>${esc(u.reason || '')}</td></tr>`).join('');
}

// Steps 1 + 2: import the mailbox and let ClaimTrail read and match every letter
$('mailbox').onclick = async () => {
  $('mailbox').disabled = true;
  $('status').textContent = 'Importing letters from the billing mailbox and reading them... please wait (about a minute for a full mailbox).';
  try {
    const out = await api('/api/reconcile', {});
    rows = out.rows;
    resetTicks();
    $('status').textContent = out.letters
      ? `Checked ${out.letters} unprocessed letter(s): ${out.filled} claim(s) filled in, ${out.pending} not finished (see the notes below; retried next time). Skipped ${out.already} e-mail(s) already processed.`
      : `Nothing new in the mailbox. ${out.already} e-mail(s) already processed.`;
    showLog(out.log);
    showUnmatched(out.unmatched);
    $('show').value = out.filled ? 'NEW' : '';
    draw();
  } catch (err) {
    $('status').textContent = `Could not reconcile: ${err.message}`;
  }
  $('mailbox').disabled = false;
};

// Step 3: summary + results table (old HMS style)
function draw() {
  $('results').hidden = false;
  const by = (r) => rows.filter((x) => x.result === r);
  const sum = (list) => list.reduce((t, x) => t + (x.cut || 0), 0);
  const cuts = [...by('FAIR_CUT'), ...by('UNFAIR_CUT')];
  const read = rows.filter((x) => x.letter_file).length;
  const flagged = rows.filter((x) => x.flags).length;
  $('summary').innerHTML = `<tr><th>Claims filled in</th><th>Total deduction (Rs.)</th><th>Appealable (Rs.)</th><th>No letter read</th><th>Warnings</th></tr>
    <tr><td>${read} of ${rows.length}</td><td class="num">${rs(sum(cuts))} (${cuts.length} claims)</td>
    <td class="num"><b>${rs(sum(by('UNFAIR_CUT')))}</b> (${by('UNFAIR_CUT').length} appeal letters)</td>
    <td>${by('NO_LETTER').length}</td><td>${flagged}</td></tr>`;
  const show = $('show').value;
  const keep = (x) => !show || (show === 'NEW' ? x.new : show === 'FLAGGED' ? x.flags : x.result === show);
  $('rows').innerHTML = rows.filter(keep).map((x) => `<tr>
    <td>${x.postable ? `<input type="checkbox" data-id="${esc(x.claim_id)}"${ticked.has(x.claim_id) ? ' checked' : ''}>` : ''}</td>
    <td>${esc(x.claim_id)}${x.new ? ' <sup class="new">NEW</sup>' : ''}</td><td>${esc(x.patient_name).toUpperCase()}</td><td>${esc(x.insurer)}</td>
    <td>${esc(x.name_on_letter || '-')}</td><td>${esc(x.matched_by || '-')}</td><td class="num">${rs(x.amount_claimed)}</td>
    <td class="num">${x.paid == null ? '' : rs(x.paid)}</td><td class="num">${x.cut > 100 ? rs(x.cut) : ''}</td>
    <td>${esc(x.reason || '')}</td><td class="res-${esc(x.result)}">${esc(RESULT[x.result] || x.result)}${x.posted ? ' &middot; posted' : ''}${x.appeal_letter ? ` <a href="#" data-appeal="${esc(x.claim_id)}">appeal</a>` : ''}</td>
    <td class="small" style="color:#B00000">${esc(x.flags || '')}</td>
    <td>${x.letter_file ? `<a href="/letters/${encodeURIComponent(x.letter_file)}" target="_blank">${x.letter_file.endsWith('.pdf') ? 'PDF' : 'E-mail'}</a>` : ''}</td></tr>`).join('');
}
$('show').onchange = draw;
$('rows').onchange = (ev) => {
  const id = ev.target.dataset && ev.target.dataset.id;
  if (id) ev.target.checked ? ticked.add(id) : ticked.delete(id);
};
// Show the AI-drafted appeal letter of a row under the table (a draft: check it before sending)
$('rows').onclick = (ev) => {
  const id = ev.target.dataset && ev.target.dataset.appeal;
  if (!id) return;
  ev.preventDefault();
  const x = rows.find((r) => r.claim_id === id);
  $('appeal-box').innerHTML = `<p><b>Appeal letter for ${esc(id)} (draft, check before sending):</b></p><pre class="appeal">${esc(x.appeal_letter)}</pre>`;
};

// Step 4: the HMS server writes the ticked results into its own database
$('post').onclick = async () => {
  $('post').disabled = true;
  try {
    const r = await api('/api/reconcile/post', { claim_ids: [...ticked] });
    $('posted').innerHTML = `Posted ${r.posted} claim(s)${r.skipped ? `, skipped ${r.skipped} already settled` : ''}. <a href="claims.html">Open Claims Register &raquo;</a>`;
    rows = (await api('/api/reconcile/results')).rows;   // refresh: posted rows are no longer postable
    resetTicks();
    draw();
  } catch (err) { $('posted').textContent = err.message; }
  $('post').disabled = false;
};

// On opening the tab: warn if there is no AI key, and show the results of earlier runs (they survive a page refresh)
(async () => {
  try {
    const st = await api('/api/reconcile/status');
    $('nokey').hidden = st.ai_ready;
    $('mailbox').disabled = !st.ai_ready;
    if (st.has_results) {
      rows = (await api('/api/reconcile/results')).rows;
      resetTicks();
      $('show').value = '';
      $('status').textContent = `Earlier results shown: ${st.waiting} waiting to be posted, ${st.posted} already posted.`;
      draw();
    }
  } catch (err) { $('status').textContent = err.message; }
})();
