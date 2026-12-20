{#
    Which schema a model is built in.

    A macro is a function written in Jinja, dbt's template language. dbt calls this one,
    by this exact name, for every model, and builds the model in the schema it returns.

    dbt's own version joins two names: a model with `schema: staging` lands in
    <target schema>_staging, which here is main_staging. That keeps two developers who
    share one warehouse apart. This warehouse is one file with one user, and the docs and
    the dashboard name the schemas `staging` and `marts`, so this version uses the custom
    name as written:

    - a model with a custom schema (set in dbt_project.yml) goes to that schema
    - a model with none goes to the target's schema, which is DuckDB's default, `main`

    The `-` inside a tag trims the whitespace beside it, so only the name is returned.
    Docs: https://docs.getdbt.com/docs/build/custom-schemas
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema }}
    {%- else -%}
        {{ custom_schema_name | trim }}
    {%- endif -%}
{%- endmacro %}
