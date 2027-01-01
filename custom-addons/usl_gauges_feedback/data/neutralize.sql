-- A copy of production must not receive feedback from real app users.
DELETE FROM ir_config_parameter WHERE key = 'usl_gauges_feedback.enabled';
