"""
agent - 

Author: 骆昊
Version: 0.0.1
"""
from deepeval.tracing import observe


@observe()
def agent_workflow(query: str):
    employee = query_employee("张三")
    permission = query_vpn_permission(employee["employee_id"])
    if not permission["has_permission"]:
        ticket = create_vpn_ticket(employee["employee_id"])
        return {
            "status": "success",
            "ticket_id": ticket["ticket_id"]
        }

    return {"status": "already_authorized"}


@observe()
def query_employee(name):
    return {
        "employee_id": "E001",
        "name": name
    }


@observe()
def query_vpn_permission(employee_id):
    return {
        "has_permission": False
    }


@observe()
def create_vpn_ticket(employee_id):
    return {
        "ticket_id": "VPN-202612-001"
    }
