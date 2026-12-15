const workerUrl = document.currentScript.dataset.serviceWorker;

if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register(workerUrl).catch((error) => {
        console.warn('Não foi possível registrar o modo offline do Confie.', error);
    });
}

const installGuide = document.querySelector('[data-pwa-install]');

if (installGuide) {
    const installButton = installGuide.querySelector('button');
    let installPrompt;

    window.addEventListener('beforeinstallprompt', (event) => {
        event.preventDefault();
        installPrompt = event;
        installButton.hidden = false;
    });

    installButton.addEventListener('click', async () => {
        if (!installPrompt) return;

        const prompt = installPrompt;
        installPrompt = null;
        installButton.hidden = true;

        try {
            await prompt.prompt();
        } catch (error) {
            console.warn('O navegador não abriu a janela de instalação.', error);
        }
    });

    window.addEventListener('appinstalled', () => {
        installGuide.hidden = true;
    });

    if (navigator.standalone) {
        installGuide.hidden = true;
    }
}
