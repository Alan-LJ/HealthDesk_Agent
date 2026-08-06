from local_collector.parsers.json_line_parser import JsonLineParser


def test_json_line_parser_valid():
    parser = JsonLineParser()
    value = parser.parse('{"sensor_type":"drink_amount","value":120,"unit":"ml"}')
    assert value == {"sensor_type": "drink_amount", "value": 120, "unit": "ml"}
    sample = parser.to_sensor_sample(value)
    assert sample is not None
    assert sample.sensor_type == "drink_amount"
    assert sample.value_json["value"] == 120


def test_json_line_parser_invalid():
    parser = JsonLineParser()
    assert parser.parse("not-json") is None
    assert parser.parse("[1, 2, 3]") is None

