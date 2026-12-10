(function () {
    'use strict';

    if (window.__availSmartPasswordToggleBound) {
        return;
    }
    window.__availSmartPasswordToggleBound = true;

    function syncButtonVisual(button, isVisible) {
        var openIcon = button.querySelector('[data-eye-open]');
        var closedIcon = button.querySelector('[data-eye-closed]');
        if (openIcon) {
            openIcon.classList.toggle('hidden', isVisible);
        }
        if (closedIcon) {
            closedIcon.classList.toggle('hidden', !isVisible);
        }
        button.setAttribute('aria-pressed', isVisible ? 'true' : 'false');
        button.setAttribute('aria-label', isVisible ? 'Hide password' : 'Show password');
    }

    // Prevent mouse clicks on the eye button from stealing focus out of the password input
    document.addEventListener('mousedown', function (event) {
        var button = event.target.closest('[data-password-toggle-btn]');
        if (button) {
            event.preventDefault();
        }
    });

    document.addEventListener('click', function (event) {
        var button = event.target.closest('[data-password-toggle-btn]');
        if (!button) {
            return;
        }

        var container = button.closest('[data-password-toggle]');
        if (!container) {
            return;
        }

        var input = container.querySelector('input[type="password"], input[type="text"]');
        if (!input) {
            return;
        }

        var wasFocused = document.activeElement === input;
        var selStart = null;
        var selEnd = null;
        try {
            selStart = input.selectionStart;
            selEnd = input.selectionEnd;
        } catch (err) {
            // Some browser states disallow selectionStart on non-text types
        }

        var showPassword = input.type === 'password';
        input.type = showPassword ? 'text' : 'password';
        syncButtonVisual(button, showPassword);

        if (wasFocused) {
            input.focus({ preventScroll: true });
            if (selStart !== null && selEnd !== null) {
                try {
                    input.setSelectionRange(selStart, selEnd);
                } catch (err) {
                    // Ignore selection errors if browser disallows on type switch
                }
            }
        }
    });

    // Re-mask any revealed password inputs right before submit so browsers handle credential saving cleanly
    document.addEventListener('submit', function (event) {
        var form = event.target;
        if (!form || typeof form.querySelectorAll !== 'function') {
            return;
        }
        var wrappers = form.querySelectorAll('[data-password-toggle]');
        for (var i = 0; i < wrappers.length; i++) {
            var input = wrappers[i].querySelector('input[type="text"]');
            var button = wrappers[i].querySelector('[data-password-toggle-btn]');
            if (input) {
                input.type = 'password';
            }
            if (button) {
                syncButtonVisual(button, false);
            }
        }
    });
})();
