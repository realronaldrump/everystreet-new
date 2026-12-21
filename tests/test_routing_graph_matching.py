from __future__ import annotations

import math

import networkx as nx
import pytest
from shapely.geometry import LineString

from routing.graph import (
    build_osmid_index,
    choose_consensus_edge_match,
    edge_length_m,
    graph_units_to_feet,
    prepare_spatial_matching_graph,
    project_linestring_coords,
    try_match_osmid,
)


def test_choose_consensus_edge_match_prefers_vote_count() -> None:
    edge, dist_ft = choose_consensus_edge_match(
        [
            ((1, 2, 0), 20.0),
            ((1, 2, 0), 24.0),
            ((3, 4, 0), 8.0),
        ],
    )
    assert edge == (1, 2, 0)
    assert math.isclose(dist_ft, 22.0, rel_tol=1e-6)


def test_graph_units_to_feet_uses_projected_crs_units() -> None:
    G = nx.MultiDiGraph()
    G.graph["crs"] = "EPSG:3857"
    distance_ft = graph_units_to_feet(G, 100.0)
    assert math.isclose(distance_ft, 328.084, rel_tol=1e-4)


def test_missing_edge_length_uses_projected_crs_linear_units() -> None:
    G = nx.MultiDiGraph()
    G.graph["crs"] = "EPSG:2276"  # US survey feet
    G.add_node(1, x=0.0, y=0.0)
    G.add_node(2, x=1_000.0, y=0.0)
    G.add_edge(1, 2, key=0)

    assert edge_length_m(G, 1, 2, 0) == pytest.approx(304.8006096)


def test_graph_units_to_feet_geographic_is_latitude_aware() -> None:
    equator = nx.MultiDiGraph()
    equator.graph["crs"] = "EPSG:4326"
    equator.add_node(1, x=-80.0, y=0.0)
    equator.add_node(2, x=-80.1, y=0.1)

    high_lat = nx.MultiDiGraph()
    high_lat.graph["crs"] = "EPSG:4326"
    high_lat.add_node(1, x=-80.0, y=60.0)
    high_lat.add_node(2, x=-80.1, y=60.1)

    d_units = 0.001
    equator_ft = graph_units_to_feet(equator, d_units)
    high_lat_ft = graph_units_to_feet(high_lat, d_units)
    assert high_lat_ft < equator_ft


def test_prepare_spatial_matching_graph_keeps_projected_graph() -> None:
    G = nx.MultiDiGraph()
    G.graph["crs"] = "EPSG:3857"
    projected, project_xy = prepare_spatial_matching_graph(G)

    assert projected is G
    x, y = project_xy(1.0, 1.0)
    assert x > 100_000.0
    assert y > 100_000.0


def test_prepare_spatial_matching_graph_projects_edge_geometry_when_missing_simplified_flag() -> (
    None
):
    G = nx.MultiDiGraph()
    G.graph["crs"] = "EPSG:4326"
    # Intentionally omit G.graph["simplified"] to reproduce OSMnx behavior where
    # node coordinates are projected but edge geometries can remain in lon/lat.
    G.add_node(1, x=-97.1594, y=31.5164)
    G.add_node(2, x=-97.1593, y=31.5163)
    G.add_edge(
        1,
        2,
        key=0,
        osmid=123,
        length=10.0,
        geometry=LineString([(-97.1594, 31.5164), (-97.1593, 31.5163)]),
    )

    projected, _ = prepare_spatial_matching_graph(G)
    geom = projected.edges[1, 2, 0]["geometry"]
    min_x, min_y, max_x, max_y = geom.bounds

    # After projection, geometry should be in projected units (meters), not degrees.
    assert max(abs(min_x), abs(max_x)) > 1_000.0
    assert max(abs(min_y), abs(max_y)) > 1_000.0


def test_project_linestring_coords_projects_points() -> None:
    coords = [[1.0, 2.0], [3.0, 4.0]]
    projected = project_linestring_coords(coords, lambda x, y: (x + 10.0, y - 5.0))
    assert projected == [[11.0, -3.0], [13.0, -1.0]]


def test_try_match_osmid_uses_node_coords_when_geometry_missing() -> None:
    G = nx.MultiDiGraph()
    G.graph["crs"] = "EPSG:4326"
    G.add_node(1, x=-97.0, y=31.0)
    G.add_node(2, x=-97.001, y=31.0)
    G.add_edge(1, 2, key=0, osmid=123, length=100.0)

    matching_graph, project_xy = prepare_spatial_matching_graph(G)
    node_xy = {
        n: (
            float(matching_graph.nodes[n]["x"]),
            float(matching_graph.nodes[n]["y"]),
        )
        for n in matching_graph.nodes
    }
    osmid_index = build_osmid_index(matching_graph)
    segment_coords = project_linestring_coords(
        [[-97.0, 31.0], [-97.001, 31.0]],
        project_xy,
    )
    assert segment_coords is not None

    edge = try_match_osmid(
        matching_graph,
        segment_coords,
        123,
        osmid_index,
        node_xy=node_xy,
    )
    assert edge == (1, 2, 0)


def test_way_id_match_uses_the_correct_side_of_a_shared_junction():
    graph = nx.MultiDiGraph(crs="EPSG:3857")
    for node in range(3):
        graph.add_node(node, x=100 * node, y=0)
    graph.add_edge(0, 1, osmid=25)
    graph.add_edge(1, 2, osmid=25)
    index = build_osmid_index(graph)
    assert try_match_osmid(graph, [[100, 0], [140, 0]], 25, index) == (1, 2, 0)
    assert try_match_osmid(graph, [[140, 0], [100, 0]], 25, index) == (1, 2, 0)


def test_reverse_direction_on_a_different_carriageway_is_not_a_substitute():
    from routing.core import make_req_id

    graph = nx.MultiDiGraph(crs="EPSG:3857")
    graph.add_node(0, x=0, y=0)
    graph.add_node(1, x=100, y=0)
    graph.add_edge(0, 1, osmid=25, length=100)
    graph.add_edge(
        1, 0, osmid=25, length=110, geometry=LineString([(100, 0), (50, 10), (0, 0)])
    )
    assert make_req_id(graph, (0, 1, 0))[1] == [(0, 1, 0)]
    graph.add_edge(1, 0, osmid=25, length=100)
    assert make_req_id(graph, (0, 1, 0))[1] == [(0, 1, 0), (1, 0, 1)]
