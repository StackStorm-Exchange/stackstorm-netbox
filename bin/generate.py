"""
Generate actions from NetBox API schema from OpenAPI v3 specification.
"""

import argparse
import os

import jinja2
import requests

RUNNING_DIR_NAME = os.path.dirname(__file__)
ACTIONS_DIR = os.path.join(RUNNING_DIR_NAME, "../actions")

RESERVED_PARAMETERS = {
    "timeout", "env", "log_level", "debug",
    "endpoint_uri", "http_verb", "get_detail_route_eligible", "fail_non_2xx",
    "save_in_key_store", "save_in_key_store_key_name", "save_in_key_store_ttl",
}


def sanitize_parameters(parameters):
    for parameter in parameters:
        if parameter["name"] == "tags":
            parameter["description"] = "Array of tag strings"

        parameter_name = parameter["name"].split("__")[0].capitalize()

        if parameter["name"].endswith("__empty"):
            parameter["description"] = f"{parameter_name} is empty/null (boolean)"

        if parameter["name"].endswith("__gt"):
            parameter["description"] = f"{parameter_name} greater than"

        if parameter["name"].endswith("__gte"):
            parameter["description"] = f"{parameter_name} greater than or equal to"

        if parameter["name"].endswith("__ic"):
            parameter["description"] = f"{parameter_name} contains (case-insensitive)"

        if parameter["name"].endswith("__ie"):
            parameter["description"] = f"{parameter_name} exact match (case-insensitive)"

        if parameter["name"].endswith("__iew"):
            parameter["description"] = f"{parameter_name} ends with (case-insensitive)"

        if parameter["name"].endswith("__isw"):
            parameter["description"] = f"{parameter_name} starts with (case-sensitive)"

        if parameter["name"].endswith("__nic"):
            parameter["description"] = f"{parameter_name} does not contain (case-insensitive)"

        if parameter["name"].endswith("__nie"):
            parameter["description"] = f"{parameter_name} inverse exact match (case-insensitive)"

        if parameter["name"].endswith("__niew"):
            parameter["description"] = f"{parameter_name} does not end with (case-insensitive)"

        if parameter["name"].endswith("__nisw"):
            parameter["description"] = f"{parameter_name} does not start with (case-sensitive)"

        if parameter["name"].endswith("__lt"):
            parameter["description"] = f"{parameter_name} less than"

        if parameter["name"].endswith("__lte"):
            parameter["description"] = f"{parameter_name} less than or equal to"

        if parameter["name"].endswith("__n"):
            parameter["description"] = f"{parameter_name} not equal to"

        if not parameter.get("description"):
            parameter["description"] = parameter_name

        if parameter.get("schema"):
            param_type = parameter["schema"]["type"]
            if param_type == "array":
                param_type = parameter["schema"].get("items", {}).get("type", "string")
            if param_type == "number":
                param_type = "integer"
            parameter["type"] = param_type
        else:
            if parameter["type"] == "number":
                parameter["type"] = "integer"

        parameter["required"] = False

    return parameters


def resolve_property_type(data):
    if "type" in data:
        return data["type"]
    for key in ("oneOf", "anyOf", "allOf"):
        for sub in data.get(key, []):
            resolved = resolve_property_type(sub)
            if resolved and resolved != "object":
                return resolved
    return "object"


def parse_component_properties(properties, required):
    """
    Parse component properties from OpenAPI v3 specification.
    """
    parameters = []
    for name, data in properties.items():
        if data.get("readOnly"):
            continue

        description = data.get("description", name.replace("_", " ").capitalize())
        title = data.get("title", description)

        parameter = {"name": name, "type": resolve_property_type(data), "description": title}

        if name in required:
            parameter["required"] = True
        else:
            parameter["required"] = False

        parameters.append(parameter)
    return sanitize_parameters(parameters)


def extract_body_ref(schema):
    if "$ref" in schema:
        return schema["$ref"]
    for branch in schema.get("oneOf", []) + schema.get("anyOf", []):
        if branch.get("type") == "array":
            continue
        ref = extract_body_ref(branch)
        if ref:
            return ref
    if "allOf" in schema:
        refs = set()
        for member in schema["allOf"]:
            ref = extract_body_ref(member)
            if ref:
                refs.add(ref)
        if len(refs) == 1:
            return refs.pop()
    return None


def path_id_type(path_spec, method_spec):
    """Type of the {id} path parameter (integer for most objects, string for e.g. background tasks)."""
    for p in path_spec.get("parameters", []) + method_spec.get("parameters", []):
        if p.get("in") == "path" and p.get("name") == "id":
            t = p.get("schema", {}).get("type", "integer")
            return "integer" if t == "number" else t
    return "integer"


def get_actions(spec):
    """
    Generate actions from NetBox API schema from OpenAPI v3 specification.
    """
    print("Generating actions...")
    actions = {}
    deferred_detail_gets = []
    for path, path_spec in spec["paths"].items():
        path = path.replace("/api", "")
        path_parts = [x.replace("-", "_") for x in path.replace("/{id}", "").strip("/").split("/")]

        for method, method_spec in path_spec.items():
            if method == "parameters":
                continue

            action_name = f'{method}.{".".join(path_parts)}'
            if "{id}" in path:
                path = path.replace("{id}", "{{ id }}")

            action = {
                "description": method_spec["description"],
                "parameters": [],
                "endpoint_uri": path,
                "immutable": True,
                "verb": method,
                "get_detail_route_eligible": True,
            }

            print(f"Processing {action_name} ...")
            content = method_spec.get("requestBody", {}).get("content", {})
            body_schema = content.get("application/json", {}).get("schema", {})
            ref = extract_body_ref(body_schema)

            if ref:
                ref_name = ref.split("/")[-1]
                schema = spec["components"]["schemas"][ref_name]
                properties = schema.get("properties")
                if properties is None:
                    print(
                        f"WARNING: component {ref_name} for {action_name} has no properties, "
                        f"no body parameters generated"
                    )
                else:
                    try:
                        required = ["id"] if method == "patch" else schema["required"]
                    except KeyError:
                        required = []
                    action["parameters"] = parse_component_properties(properties, required)
            elif content and body_schema.get("type") != "array":
                print(
                    f"WARNING: unresolved request body for {action_name} "
                    f"(content types: {list(content.keys())}), no body parameters generated"
                )

            if method == "get":
                if method_spec["operationId"].endswith("_list"):
                    action["parameters"] = sanitize_parameters(method_spec["parameters"])
                    actions[action_name] = action

                elif path.endswith("/{{ id }}/"):
                    # defer these until we have processed everything else to ensure the list
                    # endpoints are present for lookup
                    deferred_detail_gets.append((action_name, action, path_id_type(path_spec, method_spec)))
                elif "{{ id }}" in path and not path.endswith("{{ id }}"):
                    action["parameters"].append(
                        {
                            "name": "id",
                            "required": True,
                            "description": f"ID of the object.",
                            "type": "integer",
                        }
                    )
                    action["get_detail_route_eligible"] = False
                    actions[action_name] = action

            if method in ["delete", "put", "patch"]:
                action["parameters"].append(
                    {
                        "name": "id",
                        "required": True,
                        "description": f"ID of the object to {method}.",
                        "type": "integer",
                    }
                )
                actions[action_name] = action

            if method == "post":
                if "{{ id }}" not in path:
                    actions[action_name] = action

    for detailed_get, action, id_type in deferred_detail_gets:
        if detailed_get in actions:
            continue  # served by the list action (get_detail_route_eligible)
        # no list endpoint (e.g. core/background-tasks): standalone detail action with a required id
        print(f"WARNING: no list action for {detailed_get}, generating a detail-only action")
        action["parameters"].append(
            {"name": "id", "required": True, "description": "ID of the object.", "type": id_type}
        )
        action["get_detail_route_eligible"] = False
        actions[detailed_get] = action

    return actions


def delete_actions():
    """
    Removes all actions from the actions directory.
    """
    print(f"Deleting all actions from {ACTIONS_DIR}")
    current_actions_listing = os.listdir(ACTIONS_DIR)
    for item in current_actions_listing:
        if item.endswith(".yaml"):
            os.remove(os.path.join(ACTIONS_DIR, item))


def write_actions(version, actions):
    # Render new actions and write them to file
    with open("action-template.jinja2", "r") as f:
        template = jinja2.Template(f.read(), autoescape=True)

    for name, action in actions.items():
        dropped = [p["name"] for p in action["parameters"] if p["name"] in RESERVED_PARAMETERS]
        if dropped:
            print(f"WARNING: {name}: reserved parameter(s) dropped: {', '.join(dropped)}")
            action["parameters"] = [p for p in action["parameters"] if p["name"] not in RESERVED_PARAMETERS]
        template_vars = {"version": version, "action_name": name, **action}
        rendered = template.render(template_vars)
        with open(os.path.join(ACTIONS_DIR, f"{name}.yaml"), "w") as f:
            f.write(rendered + "\n")

    print(f"Wrote {len(actions)} actions to {ACTIONS_DIR}")


def main():
    """
    Main entry point.
    """
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--url",
        type=str,
        default="https://demo.netbox.dev/api/schema?format=json",
        help="NetBox hostname",
    )
    parser.add_argument(
        "--skip-ssl",
        action="store_false",
        default=True,
        help="Disable SSL certificate verification",
    )

    args = parser.parse_args()
    url = str(args.url).rstrip("/")

    try:
        print(f"Connecting to {url}...")
        response = requests.get(f"{url}", verify=args.skip_ssl)
        response.raise_for_status()
        spec = response.json()
    except requests.RequestException as e:
        print(f"Failed to fetch schema: {e}")
        exit(1)

    # Generate actions from schema
    actions = get_actions(spec)
    # Delete all existing actions
    delete_actions()
    # Write actions to file
    versions = spec["info"]["version"].split(" ")[0].split(".")
    write_actions(f"{versions[0]}.{versions[1]}", actions)


if __name__ == "__main__":
    main()
