document.addEventListener('DOMContentLoaded', function() {
    // Auto-dismiss das mensagens flash após 5 segundos
    const alerts = document.querySelectorAll('.alert');
    alerts.forEach(function(alert) {
        setTimeout(function() {
            alert.style.transition = 'opacity 0.5s ease';
            alert.style.opacity = '0';
            setTimeout(() => alert.remove(), 500);
        }, 5000);
    });

    // Confirmação de segurança para botões de exclusão
    const botoesExclusao = document.querySelectorAll('.btn-confirm-delete');
    botoesExclusao.forEach(function(botao) {
        botao.addEventListener('click', function(e) {
            if (!confirm('Tem certeza que deseja prosseguir com esta exclusão? Esta ação não poderá ser desfeita.')) {
                e.preventDefault();
            }
        });
    });
});