"""Skills tab and REST API."""

from flask import Blueprint, jsonify, render_template, request

from ..db import get_db
from ..services import skills

bp = Blueprint("skills", __name__)


@bp.errorhandler(skills.SkillError)
def skill_error(error):
    return jsonify(error=str(error)), 404 if str(error) == "Skill not found." else 400


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise skills.SkillError("Send a JSON object.")
    return {key: value for key, value in data.items() if key in skills.FIELDS}


@bp.get("/skills")
def index():
    return render_template("skills.html", page="skills", page_title="Skills")


@bp.get("/api/skills")
def list_all():
    return jsonify(skills=skills.list_skills(get_db()))


@bp.post("/api/skills")
def create():
    skill = skills.create_skill(get_db(), _body())
    get_db().commit()
    return jsonify(skill=skill), 201


@bp.patch("/api/skills/<int:skill_id>")
def update(skill_id):
    skill = skills.update_skill(get_db(), skill_id, _body())
    get_db().commit()
    return jsonify(skill=skill)


@bp.delete("/api/skills/<int:skill_id>")
def delete(skill_id):
    skills.delete_skill(get_db(), skill_id)
    get_db().commit()
    return jsonify(ok=True)
