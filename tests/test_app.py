from appart_lyon.app import PROJECT_URL, USER_AGENT


def test_user_agent_names_the_app_its_version_and_a_contact() -> None:
    name, _, rest = USER_AGENT.partition("/")
    app_version = rest.split(" ")[0]

    assert name == "appart-lyon"
    assert app_version[0].isdigit()
    assert PROJECT_URL in USER_AGENT
