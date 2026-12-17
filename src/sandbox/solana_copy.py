"""English, Spanish and Russian labels for the Solana recovery exercise."""

from .copy import page_copy as sandbox_page_copy

_LOCALES = {"en": 0, "es": 1, "ru": 2}
_COMMON = (
    "skip",
    "languages",
    "build",
    "build_version",
    "build_commit",
    "build_deployed",
    "build_unknown",
    "errors",
)

_TEXT = {
    "title": (
        "Solana transfer recovery",
        "Recuperación de transferencias Solana",
        "Восстановление переводов Solana",
    ),
    "back": ("Back to sandbox", "Volver al entorno de pruebas", "Вернуться на стенд"),
    "intro": (
        "See what happens when a worker stops after a transfer commits and before it can "
        "record the acknowledgement. Recover the existing receipt and verify the balances.",
        "Observa qué ocurre cuando el proceso se detiene después de confirmar una transferencia "
        "y antes de registrar el acuse. Recupera el recibo existente y comprueba los saldos.",
        "Посмотрите, что происходит, когда обработчик останавливается после фиксации "
        "перевода и до записи подтверждения. Восстановите имеющуюся квитанцию и проверьте "
        "балансы.",
    ),
    "environment": ("Local simulation", "Simulación local", "Локальная симуляция"),
    "scope": (
        "LiteSVM executes signed test transfers. PostgreSQL tracks recovery. All funds and "
        "addresses are synthetic.",
        "LiteSVM ejecuta las transferencias de prueba firmadas. PostgreSQL registra la "
        "recuperación. Los fondos y las direcciones son sintéticos.",
        "LiteSVM выполняет подписанные тестовые переводы. PostgreSQL хранит данные "
        "восстановления. Средства и адреса синтетические.",
    ),
    "ledger": ("Ledger snapshot", "Estado del registro", "Состояние реестра"),
    "balance": ("Current payer balance", "Saldo actual del pagador", "Текущий баланс плательщика"),
    "starting_balance": ("Starting balance", "Saldo inicial", "Начальный баланс"),
    "unit": ("lamports", "lamports", "лампортов"),
    "debits": ("Committed debits", "Débitos confirmados", "Выполненные списания"),
    "acknowledgements": (
        "Worker acknowledgements",
        "Acuses registrados",
        "Подтверждения обработчика",
    ),
    "fees": ("Fees charged", "Comisiones cobradas", "Списанные комиссии"),
    "amount": ("Transferred amount", "Importe transferido", "Сумма переводов"),
    "payer": ("Payer address", "Dirección del pagador", "Адрес плательщика"),
    "ledger_id": ("Ledger ID", "ID del registro", "ID реестра"),
    "transfers": ("Test transfers", "Transferencias de prueba", "Тестовые переводы"),
    "empty_transfers": (
        "Open the review to inspect the four transfer amounts and recipient addresses "
        "before approving the batch.",
        "Abre la revisión para consultar los cuatro importes y las direcciones de destino "
        "antes de aprobar el lote.",
        "Откройте проверку, чтобы увидеть суммы четырёх переводов и адреса получателей до "
        "подтверждения пакета.",
    ),
    "transfer": ("Transfer", "Transferencia", "Перевод"),
    "recipient": ("Recipient address", "Dirección de destino", "Адрес получателя"),
    "fee": ("Fee", "Comisión", "Комиссия"),
    "signature": ("Transaction signature", "Firma de la transacción", "Подпись транзакции"),
    "restored": (
        "Acknowledgement recovered",
        "Acuse recuperado",
        "Подтверждение восстановлено",
    ),
    "timeline": ("Recovery timeline", "Etapas de recuperación", "Ход восстановления"),
    "step_current": ("Current", "Actual", "Текущий этап"),
    "step_done": ("Recorded", "Registrado", "Зафиксировано"),
    "step_pending": ("Pending", "Pendiente", "В ожидании"),
    "reset": ("Reset demo", "Reiniciar demostración", "Сбросить демонстрацию"),
}

_STAGE_TEXT = {
    "new": {
        "status": ("Ready to prepare", "Lista para preparar", "Можно начать подготовку"),
        "title": (
            "Prepare four test transfers",
            "Prepara cuatro transferencias",
            "Подготовьте четыре перевода",
        ),
        "description": (
            "Generate a fresh test ledger and review the four synthetic transfers before "
            "approving them.",
            "Genera un registro de prueba y revisa las cuatro transferencias sintéticas antes "
            "de aprobarlas.",
            "Создайте тестовый реестр и проверьте четыре синтетических перевода перед "
            "подтверждением.",
        ),
        "button": (
            "Review four transfers",
            "Revisar cuatro transferencias",
            "Проверить четыре перевода",
        ),
    },
    "ready": {
        "status": ("Awaiting approval", "Pendiente de aprobación", "Ожидает подтверждения"),
        "title": (
            "Approve and interrupt",
            "Aprueba e interrumpe",
            "Подтвердите и прервите выполнение",
        ),
        "description": (
            "Review the recipients and amounts. Approving commits all four transfers and "
            "simulates the worker stopping before it records the fourth acknowledgement.",
            "Revisa los destinatarios y los importes. La aprobación confirma las cuatro "
            "transferencias y simula que el proceso se detiene antes de registrar el cuarto acuse.",
            "Проверьте адреса и суммы. После подтверждения выполняются все четыре перевода. "
            "Обработчик имитирует остановку до записи четвёртого подтверждения.",
        ),
        "button": (
            "Approve transfers and simulate interruption",
            "Aprobar transferencias y simular interrupción",
            "Подтвердить переводы и имитировать остановку",
        ),
    },
    "interrupted": {
        "status": ("Worker interrupted", "Proceso interrumpido", "Обработчик остановлен"),
        "title": (
            "Recover the fourth receipt",
            "Recupera el cuarto recibo",
            "Восстановите четвёртую квитанцию",
        ),
        "description": (
            "All four debits committed. The worker recorded three acknowledgements and left "
            "the fourth outcome unknown. Recovery matches the already committed transfer to "
            "its receipt without sending it again.",
            "Se confirmaron los cuatro débitos. El proceso registró tres acuses y dejó el "
            "resultado del cuarto como desconocido. La recuperación asocia la transferencia "
            "ya confirmada con su recibo sin volver a enviarla.",
            "Все четыре списания выполнены. Обработчик записал три подтверждения, а исход "
            "четвёртого остался неизвестен для него. Восстановление находит существующую "
            "квитанцию по уже выполненному переводу без повторной отправки.",
        ),
        "button": (
            "Recover stored receipt",
            "Recuperar recibo guardado",
            "Восстановить сохранённую квитанцию",
        ),
    },
    "recovered": {
        "status": ("Receipt recovered", "Recibo recuperado", "Квитанция восстановлена"),
        "title": (
            "Verify replay safety",
            "Comprueba la seguridad de la repetición",
            "Проверьте повтор запроса",
        ),
        "description": (
            "The fourth receipt is recorded. Submit the same request again to check that it "
            "returns the original signatures and adds no debit or fee.",
            "El cuarto recibo ya está registrado. Envía la misma solicitud para comprobar que "
            "devuelve las firmas originales y conserva los débitos y las comisiones.",
            "Четвёртая квитанция записана. Повторите тот же запрос и убедитесь, что "
            "подписи, число списаний и комиссии совпадают с прежними.",
        ),
        "button": ("Replay same request", "Repetir la misma solicitud", "Повторить тот же запрос"),
    },
    "replayed": {
        "status": ("Replay verified", "Repetición verificada", "Повтор проверен"),
        "title": (
            "Replay returned the original receipts",
            "La repetición devolvió los recibos originales",
            "Повтор вернул исходные квитанции",
        ),
        "description": (
            "The signatures, payer balance, debit count and fees match the recovered ledger. "
            "You can repeat the check or reset the demo to prepare a fresh ledger.",
            "Las firmas, el saldo del pagador, los débitos y las comisiones coinciden con el "
            "registro recuperado. Puedes repetir la comprobación o reiniciar la demostración "
            "para preparar un registro nuevo.",
            "Подписи, баланс плательщика, число списаний и комиссии совпадают с данными "
            "после восстановления. Можно повторить проверку или сбросить демонстрацию для "
            "подготовки нового реестра.",
        ),
        "button": ("Replay same request", "Repetir la misma solicitud", "Повторить тот же запрос"),
    },
}

_ACTIONS = {
    "new": "start",
    "ready": "interrupt",
    "interrupted": "recover",
    "recovered": "replay",
    "replayed": "replay",
}

_TRANSACTION_STATES = {
    "prepared": ("Prepared", "Preparada", "Подготовлен"),
    "outcome_unknown": ("Outcome unknown", "Resultado desconocido", "Исход неизвестен"),
    "accepted": ("Accepted", "Aceptada", "Принят"),
}

_TIMELINE = {
    "ready": (
        ("Review", "Revisión", "Проверка"),
        (
            "Four transfers are prepared for approval.",
            "Cuatro transferencias quedan preparadas para aprobarlas.",
            "Четыре перевода подготовлены к подтверждению.",
        ),
    ),
    "interrupted": (
        ("Interruption", "Interrupción", "Остановка"),
        (
            "The fourth transfer commits before its acknowledgement is recorded.",
            "La cuarta transferencia se confirma antes de que se registre su acuse.",
            "Четвёртый перевод выполняется до записи подтверждения.",
        ),
    ),
    "recovered": (
        ("Recovery", "Recuperación", "Восстановление"),
        (
            "Recovery finds the existing receipt and records the acknowledgement.",
            "La recuperación encuentra el recibo existente y registra el acuse.",
            "Обработчик находит существующую квитанцию и записывает подтверждение.",
        ),
    ),
    "replayed": (
        ("Replay check", "Comprobación de repetición", "Проверка повтора"),
        (
            "A repeated request returns the same signatures and balances.",
            "Una solicitud repetida devuelve las mismas firmas y saldos.",
            "Повторный запрос возвращает те же подписи и балансы.",
        ),
    ),
}


def page_copy(locale: str) -> dict:
    """Select a supported language, with English as the default."""
    index = _LOCALES.get(locale, 0)
    base = sandbox_page_copy(locale)
    positions = tuple(_TIMELINE)
    return {
        **{key: base[key] for key in _COMMON},
        **{key: values[index] for key, values in _TEXT.items()},
        "stages": {
            name: {"action": _ACTIONS[name], **{key: values[index] for key, values in item.items()}}
            for name, item in _STAGE_TEXT.items()
        },
        "transaction_states": {key: values[index] for key, values in _TRANSACTION_STATES.items()},
        "steps": [
            {
                "stage": name,
                "title": title[index],
                "description": description[index],
                "complete_in": positions[position + 1 :],
            }
            for position, (name, (title, description)) in enumerate(_TIMELINE.items())
        ],
    }
