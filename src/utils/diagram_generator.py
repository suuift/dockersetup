import os
import tempfile
import webview
from src.apps.loader import get_apps_list

HTML_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
    <title>Interactive Topology Diagram</title>
    <script src="https://cdn.jsdelivr.net/npm/mermaid/dist/mermaid.min.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/svg-pan-zoom/dist/svg-pan-zoom.min.js"></script>
    <style>
        body { margin: 0; padding: 0; overflow: hidden; background-color: #1e1e1e; color: white; font-family: sans-serif; }
        #container { width: 100vw; height: 100vh; display: flex; justify-content: center; align-items: center; }
    </style>
</head>
<body>
    <div id="container">
        <div id="graph-source" style="display: none;">
%%MERMAID_CODE%%
        </div>
    </div>
    <script>
        mermaid.initialize({ startOnLoad: false, theme: 'dark', securityLevel: 'loose' });
        window.onload = async function() {
            const graphDef = document.getElementById('graph-source').textContent.trim();
            const { svg } = await mermaid.render('mermaid-svg', graphDef);
            const container = document.getElementById('container');
            container.innerHTML = svg;
            
            const svgElement = container.querySelector('svg');
            svgElement.style.width = '100%';
            svgElement.style.height = '100%';
            
            // Initialize pan and zoom
            svgPanZoom(svgElement, {
                zoomEnabled: true,
                controlIconsEnabled: true,
                fit: true,
                center: true,
                minZoom: 0.1,
                maxZoom: 10
            });
        };
    </script>
</body>
</html>
"""

def generate_and_show_diagram(selected_keys: list[str], deploy_dir: str):
    apps = get_apps_list()
    
    # Filter selected apps
    selected_apps = [app for app in apps if app.key in selected_keys]
    
    # Group by stack_group
    groups = {}
    for app in selected_apps:
        group = app.stack_group or "Ungrouped"
        group = group.title()
        if group not in groups:
            groups[group] = []
        groups[group].append(app)
        
    mermaid_lines = ["graph TD"]
    
    # Build subgraphs
    for group_name, group_apps in groups.items():
        safe_group_name = group_name.replace(" ", "_")
        mermaid_lines.append(f"    subgraph {safe_group_name} [{group_name}]")
        for app in group_apps:
            safe_key = app.key.replace("-", "_")
            # Create node
            mermaid_lines.append(f"        {safe_key}[\"{app.name}\"]")
            # Add click link if there's a port
            if app.port and app.port > 0:
                mermaid_lines.append(f"        click {safe_key} \"http://localhost:{app.port}\" \"Open {app.name}\" _blank")
        mermaid_lines.append("    end")
        
    # TODO: We could add edges based on dependencies if we track them in the future.
    # Currently just displaying nodes grouped by category.
    
    mermaid_code = "\\n".join(mermaid_lines)
    html_content = HTML_TEMPLATE.replace("%%MERMAID_CODE%%", mermaid_code)
    
    # Write to a temporary file in the deploy dir
    fd, temp_path = tempfile.mkstemp(suffix=".html", prefix="topology_", dir=deploy_dir)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(html_content)
        
    # Open the webview window
    webview.create_window(
        title='dockersetup Topology Map',
        url=f'file:///{temp_path}'.replace('\\\\', '/'),
        width=1000,
        height=700,
        background_color='#1e1e1e'
    )
    webview.start()
