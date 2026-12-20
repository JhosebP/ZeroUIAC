from dataclasses import replace

from main import (
    format_metric_rate,
    print_adaptation_summary,
    print_outcome_summary,
    print_session_summary,
    print_startup_banner,
)
from modules.adaptation.adaptive_actions import AdaptiveAction
from modules.adaptation.adaptive_channel_weights import ChannelWeightsSnapshot
from modules.adaptation.adaptive_parameters import AdaptiveParametersSnapshot
from modules.adaptation.adaptive_runtime_controller import AdaptationStepResult


def example_result():
    return AdaptationStepResult(
        action=AdaptiveAction.DECREASE_HEAD_SENSITIVITY,
        changed=True,
        reward=0.38,
        fatigue_score=0.42,
        state_key=('low', 'high', 'medium', 'head', 'short'),
        epsilon=0.0835,
        parameters_before=AdaptiveParametersSnapshot(1.05, 1.0),
        parameters_after=AdaptiveParametersSnapshot(1.0, 1.0),
        weights_before=ChannelWeightsSnapshot(1.0, 1.05, 1.0, 1.0),
        weights_after=ChannelWeightsSnapshot(1.0, 1.05, 1.0, 1.0),
        action_failure_rate=0.0,
        drag_failure_rate=0.0,
        correction_rate=0.04,
    )


def test_console_observer_formats_state_rates_and_actual_transitions(capsys):
    result = example_result()
    print_adaptation_summary(result)
    output = capsys.readouterr().out
    assert output.count('[ADAPTACIÓN]') == 1
    assert f'state_key: {result.state_key}' in output
    assert 'Canal dominante: head' in output
    assert 'Fallos acciones: 0.00' in output
    assert 'Fallos arrastre: 0.00' in output
    assert 'Correcciones cursor: 0.04' in output
    assert 'Fatiga: 0.42' in output
    assert 'Recompensa: 0.380' in output
    assert 'Acción elegida: DECREASE_HEAD_SENSITIVITY' in output
    assert 'Cambio aplicado: Sí' in output
    assert 'Cabeza: 1.05 -> 1.00' in output
    assert 'Cabeza: 1.05 -> 1.05' in output
    assert 'Extremidad: 1.00 -> 1.00' in output
    assert 'Epsilon: 0.0835' in output


def test_console_observer_marks_no_change_and_pending_first_reward(capsys):
    result = example_result()
    print_adaptation_summary(replace(
        result, action=AdaptiveAction.NO_CHANGE, changed=False, reward=None,
        parameters_after=result.parameters_before,
    ))
    output = capsys.readouterr().out
    assert 'Acción elegida: NO_CHANGE' in output
    assert 'Cambio aplicado: No' in output
    assert 'Recompensa: pendiente de confirmar (transición NO_CHANGE recién propuesta)' in output
    assert 'primera adaptación' not in output
    assert 'Cambio provisional: no aplicado (NO_CHANGE)' in output
    assert 'Cabeza: 1.05 -> 1.05' in output


def test_console_observer_handles_unavailable_optional_snapshots(capsys):
    print_adaptation_summary(replace(
        example_result(), parameters_before=None, parameters_after=None,
        weights_before=None, weights_after=None,
    ))
    assert 'Cabeza: no disponible -> no disponible' in capsys.readouterr().out


def test_console_observer_distinguishes_pending_proposals_and_no_change(capsys):
    result = example_result()
    pending_proposal = replace(
        result,
        action=AdaptiveAction.INCREASE_HEAD_SENSITIVITY,
        changed=True,
        reward=None,
        parameters_before=AdaptiveParametersSnapshot(1.0, 1.0),
        parameters_after=AdaptiveParametersSnapshot(1.05, 1.0),
    )
    print_adaptation_summary(pending_proposal)
    output = capsys.readouterr().out
    assert 'Transición evaluada: ninguna' in output
    assert 'Acción propuesta: INCREASE_HEAD_SENSITIVITY' in output
    assert 'Cambio provisional: aplicado' in output
    assert 'Recompensa: pendiente de confirmar (acción recién propuesta)' in output
    assert 'primera adaptación' not in output
    assert 'NO_CHANGE recién propuesta' not in output

    print_adaptation_summary(replace(
        pending_proposal,
        action=AdaptiveAction.NO_CHANGE,
        changed=False,
        parameters_after=pending_proposal.parameters_before,
    ))
    output = capsys.readouterr().out
    assert 'Cambio provisional: no aplicado (NO_CHANGE)' in output
    assert 'Recompensa: pendiente de confirmar (transición NO_CHANGE recién propuesta)' in output
    assert 'primera adaptación' not in output


def test_console_observer_attributes_confirmed_reward_and_new_proposal(capsys):
    result = replace(
        example_result(),
        action=AdaptiveAction.INCREASE_HEAD_SENSITIVITY,
        changed=True,
        reward=0.5,
        evaluation_status='confirmed',
        evaluated_action=AdaptiveAction.INCREASE_VOICE_WEIGHT,
        parameters_before=AdaptiveParametersSnapshot(1.0, 1.0),
        parameters_after=AdaptiveParametersSnapshot(1.05, 1.0),
    )
    print_adaptation_summary(result)
    output = capsys.readouterr().out
    assert 'Transición evaluada: INCREASE_VOICE_WEIGHT (confirmada)' in output
    assert 'Acción propuesta: INCREASE_HEAD_SENSITIVITY' in output
    assert 'Recompensa: 0.500 (transición evaluada confirmada: INCREASE_VOICE_WEIGHT)' in output
    assert 'Cambio provisional: aplicado' in output
    assert 'Fallos acciones: 0.00' in output


def test_console_observer_shows_discard_status_diagnostic_and_restoration(capsys):
    pending_after_discard = replace(
        example_result(),
        action=AdaptiveAction.INCREASE_HEAD_SENSITIVITY,
        changed=True,
        reward=None,
        parameters_before=AdaptiveParametersSnapshot(1.0, 1.0),
        parameters_after=AdaptiveParametersSnapshot(1.05, 1.0),
        last_discarded_action=AdaptiveAction.DECREASE_VOICE_WEIGHT,
        last_discard_status='discarded',
        last_discard_diagnostic='insufficient_evidence',
        last_restored=True,
    )
    print_adaptation_summary(pending_after_discard)
    output = capsys.readouterr().out
    assert (
        'Último descarte: DECREASE_VOICE_WEIGHT '
        '(estado: discarded; diagnóstico: insufficient_evidence; restauración: confirmada)'
    ) in output
    assert 'Recompensa: pendiente de confirmar (acción recién propuesta)' in output

    rolled_back = replace(
        pending_after_discard,
        action=AdaptiveAction.NO_CHANGE,
        changed=False,
        evaluation_status='rollback',
        evaluated_action=AdaptiveAction.DECREASE_VOICE_WEIGHT,
        parameters_after=pending_after_discard.parameters_before,
        last_discard_status='rollback',
        last_discard_diagnostic='deterioration',
        last_restored=False,
    )
    print_adaptation_summary(rolled_back)
    output = capsys.readouterr().out
    assert 'Transición evaluada: DECREASE_VOICE_WEIGHT (revertida)' in output
    assert 'Recompensa: no disponible (transición evaluada revertida)' in output
    assert (
        'Último descarte: DECREASE_VOICE_WEIGHT '
        '(estado: rollback; diagnóstico: deterioration; restauración: no confirmada)'
    ) in output
    assert 'Cambio provisional: no aplicado (NO_CHANGE)' in output


def test_console_observer_marks_zero_or_missing_denominators_as_not_evaluable(capsys):
    result = replace(
        example_result(),
        action_failure_evaluable=False,
        drag_failure_evaluable=False,
        correction_evaluable=False,
    )
    print_adaptation_summary(result)
    output = capsys.readouterr().out
    assert 'Fallos acciones: No evaluable' in output
    assert 'Fallos arrastre: No evaluable' in output
    assert 'Correcciones cursor: No evaluable' in output
    assert 'Fallos acciones: 0.00' not in output
    assert 'Correcciones cursor: 0.04' not in output
    assert result.action_failure_rate == 0.0
    assert result.drag_failure_rate == 0.0
    assert result.correction_rate == 0.04
    assert result.reward == 0.38

    missing = replace(
        example_result(),
        action_failure_rate=None,
        drag_failure_evaluable=True,
        correction_rate=None,
        correction_evaluable=True,
    )
    print_adaptation_summary(missing)
    output = capsys.readouterr().out
    assert 'Fallos acciones: No evaluable' in output
    assert 'Fallos arrastre: 0.00' in output
    assert 'Correcciones cursor: No evaluable' in output


def test_startup_banner_uses_stable_product_name(capsys):
    print_startup_banner()
    output = capsys.readouterr().out
    assert 'ZeroUI-AC' in output
    assert 'SPRINT' not in output.upper()


def outcome_summary(**overrides):
    summary = {
        'action_attempts': 0, 'action_successes': 0, 'action_failures': 0,
        'action_success_rate': 0.0,
        'drag_attempts': 0, 'drag_successes': 0, 'drag_failures': 0,
        'drag_success_rate': 0.0,
        'cursor_samples': 0, 'correction_events': 0, 'correction_rate': 0.0,
    }
    summary.update(overrides)
    return summary


def session_summary(*, total_events, error_events, error_rate=None):
    metrics = {
        'duration_seconds': 1.0, 'total_events': total_events,
        'action_events': 0, 'cursor_events': 0, 'error_events': error_events,
        'channel_switches': 0, 'source_counts': {},
    }
    if error_rate is not None:
        metrics['error_rate'] = error_rate
    return {'metrics': metrics, 'fatigue': {'score': None, 'level': 'unavailable', 'components': {}}}


def test_outcome_rates_are_not_evaluable_without_attempts_or_samples(capsys):
    print_outcome_summary(outcome_summary(drag_attempts=1))
    output = capsys.readouterr().out
    assert 'Tasa exito acciones: No evaluable' in output
    assert 'Tasa exito arrastre: No evaluable' in output
    assert 'Tasa correcciones: No evaluable' in output
    assert '0.00%' not in output


def test_outcome_action_and_correction_rates_use_real_denominators(capsys):
    print_outcome_summary(outcome_summary(
        action_attempts=4, action_successes=4, action_failures=0, action_success_rate=1.0,
        cursor_samples=4, correction_events=1, correction_rate=0.25,
    ))
    output = capsys.readouterr().out
    assert 'Tasa exito acciones: 100.00%' in output
    assert 'Tasa correcciones: 25.00%' in output

    print_outcome_summary(outcome_summary(
        action_attempts=4, action_successes=0, action_failures=4, action_success_rate=0.0,
        cursor_samples=4, correction_events=0, correction_rate=0.0,
    ))
    output = capsys.readouterr().out
    assert 'Tasa exito acciones: 0.00%' in output
    assert 'Tasa correcciones: 0.00%' in output

    print_outcome_summary(outcome_summary(
        action_attempts=4, action_successes=1, action_failures=3, action_success_rate=0.25,
        cursor_samples=4, correction_events=4, correction_rate=1.0,
    ))
    output = capsys.readouterr().out
    assert 'Tasa exito acciones: 25.00%' in output
    assert 'Tasa correcciones: 100.00%' in output


def test_drag_rate_uses_completed_drags_not_attempts(capsys):
    print_outcome_summary(outcome_summary(
        drag_attempts=5, drag_successes=2, drag_failures=2, drag_success_rate=0.5,
    ))
    output = capsys.readouterr().out
    assert 'Tasa exito arrastre: 50.00%' in output

    print_outcome_summary(outcome_summary(
        drag_attempts=0, drag_successes=0, drag_failures=0, drag_success_rate=0.0,
    ))
    output = capsys.readouterr().out
    assert 'Tasa exito arrastre: No evaluable' in output

    print_outcome_summary(outcome_summary(
        drag_attempts=1, drag_successes=0, drag_failures=0, drag_success_rate=0.0,
    ))
    output = capsys.readouterr().out
    assert 'Tasa exito arrastre: No evaluable' in output

    print_outcome_summary(outcome_summary(
        drag_attempts=5, drag_successes=2, drag_failures=0, drag_success_rate=1.0,
    ))
    output = capsys.readouterr().out
    assert 'Tasa exito arrastre: 100.00%' in output

    print_outcome_summary(outcome_summary(
        drag_attempts=5, drag_successes=0, drag_failures=2, drag_success_rate=0.0,
    ))
    output = capsys.readouterr().out
    assert 'Tasa exito arrastre: 0.00%' in output


def test_session_error_rate_is_not_evaluable_without_events(capsys):
    print_session_summary(session_summary(total_events=0, error_events=0, error_rate=0.0))
    output = capsys.readouterr().out
    assert 'Tasa de error: No evaluable' in output
    assert 'Tasa de error: 0.00%' not in output


def test_session_error_rate_formats_evaluated_cases(capsys):
    for total, errors, rate, expected in (
        (10, 0, 0.0, '0.00%'),
        (100, 25, 0.25, '25.00%'),
        (10, 10, 1.0, '100.00%'),
    ):
        print_session_summary(session_summary(total_events=total, error_events=errors, error_rate=rate))
        output = capsys.readouterr().out
        assert f'Tasa de error: {expected}' in output


def test_rate_presentation_rejects_missing_data():
    assert format_metric_rate(None, 0, 0.0) == 'No evaluable'
    assert format_metric_rate(0, 0, 0.0) == 'No evaluable'
    assert format_metric_rate(None, 10, None) == 'No evaluable'
    assert format_metric_rate(None, None, 0.0) == 'No evaluable'
    assert format_metric_rate(0, 10) == '0.00%'
