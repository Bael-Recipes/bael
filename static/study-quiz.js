'use strict';

for (const form of document.querySelectorAll('[data-study-quiz]')) {
  const questions = [...form.querySelectorAll('[data-study-question]')];
  const score = form.querySelector('[data-study-score]');
  const check = form.querySelector('[type="submit"]');
  const retry = form.querySelector('[type="reset"]');
  if (!questions.length || !score || !check || !retry) continue;

  const getChoices = question => [...question.querySelectorAll('input[type="radio"]')];

  // Clear any browser-restored answers before showing the quiz.
  form.reset();

  form.addEventListener('submit', event => {
    event.preventDefault();
    if (!form.checkValidity() || check.hidden) return;

    let total = 0;
    for (const question of questions) {
      const choices = getChoices(question);
      const correct = Number(question.dataset.correct);
      const passed = choices.some(choice => choice.checked && Number(choice.value) === correct);
      if (passed) total++;
      question.dataset.studyResult = passed ? 'correct' : 'incorrect';
      question.querySelector('[data-study-outcome]').textContent = passed ? 'Correct.' : 'Not quite.';
      question.querySelector('[data-study-feedback]').hidden = false;
      for (const choice of choices) choice.disabled = true;
    }

    score.textContent = `You got ${total} out of ${questions.length} correct.`;
    score.hidden = false;
    check.hidden = true;
    retry.hidden = false;
    score.focus();
  });

  form.addEventListener('reset', event => {
    event.preventDefault();
    for (const question of questions) {
      delete question.dataset.studyResult;
      question.querySelector('[data-study-feedback]').hidden = true;
      question.querySelector('[data-study-outcome]').textContent = '';
      for (const choice of getChoices(question)) {
        choice.disabled = false;
        choice.checked = false;
      }
    }
    score.hidden = true;
    score.textContent = '';
    check.hidden = false;
    retry.hidden = true;
    getChoices(questions[0])[0]?.focus();
  });

  form.hidden = false;
}
