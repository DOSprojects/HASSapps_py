{{ fullname | escape | underline }}

{% if modules %}
.. automodule:: {{ fullname }}
   :no-members:
   :no-undoc-members:
   :no-private-members:
   :no-show-inheritance:

.. autosummary::
   :toctree:
   :recursive:
{% for item in modules %}
   {{ item }}
{%- endfor %}
{% else %}
.. automodule:: {{ fullname }}
   :members:
   :undoc-members:
   :private-members:
   :show-inheritance:
{% endif %}
