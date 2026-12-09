'use strict';

const editor = document.querySelector('[data-study-editor]');
if (editor) {
  const statusLine = document.getElementById('studyAdminStatus');
  const buttons = [...editor.querySelectorAll('[data-study-action]')];
  for (const button of buttons) {
    button.addEventListener('click', async () => {
      const action = button.dataset.studyAction;
      if (action === 'unpublish' && !confirm('Remove this quiz and revision pack from the public site? The recipe stays published.')) return;
      const wasDisabled = buttons.map(item => item.disabled);
      buttons.forEach(item => { item.disabled = true; });
      statusLine.classList.remove('error');
      statusLine.textContent = action === 'generate' ? 'Generating your private study pack…' : 'Saving…';
      try {
        const result = await fetch(editor.dataset.endpoint + action, {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            csrf: document.getElementById('studyCsrf').value,
            version: button.dataset.version
          })
        });
        if (!result.ok) {
          const data = await result.json().catch(() => ({}));
          throw new Error(data.error || 'Could not save the study pack. Refresh and try again.');
        }
        location.reload();
      } catch (error) {
        statusLine.textContent = error.message;
        statusLine.classList.add('error');
        buttons.forEach((item, index) => { item.disabled = wasDisabled[index]; });
      }
    });
  }
}
