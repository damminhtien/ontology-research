local features = osm2pgsql.define_table({
    name = 'features',
    ids = {
        type = 'any',
        id_column = 'osm_id',
        type_column = 'osm_type',
        create_index = 'primary_key',
    },
    columns = {
        { column = 'version', type = 'int4', not_null = true },
        { column = 'osm_timestamp', type = 'timestamptz', not_null = true },
        { column = 'tags', type = 'jsonb', not_null = true },
        { column = 'node_refs', type = 'jsonb' },
        { column = 'members', type = 'jsonb' },
        { column = 'geom', type = 'geometry', projection = 4326 },
    },
})

local function insert_feature(object, node_refs, members, geom)
    features:insert({
        version = object.version,
        osm_timestamp = object.timestamp,
        tags = object.tags,
        node_refs = node_refs,
        members = members,
        geom = geom,
    })
end

function osm2pgsql.process_node(object)
    insert_feature(object, nil, nil, object:as_point())
end

function osm2pgsql.process_untagged_node(object)
    insert_feature(object, nil, nil, object:as_point())
end

local function process_way(object)
    insert_feature(object, object.nodes, nil, object:as_linestring())
end

local function relation_members(object)
    local members = {}
    for _, member in ipairs(object.members) do
        table.insert(members, {
            type = string.upper(member.type),
            ref = member.ref,
            role = member.role or '',
        })
    end
    return members
end

function osm2pgsql.process_way(object)
    process_way(object)
end

function osm2pgsql.process_untagged_way(object)
    process_way(object)
end

local function relation_geometry(object)
    local relation_type = object.tags.type
    if relation_type == 'multipolygon' or relation_type == 'boundary' then
        return object:as_multipolygon()
    end
    if relation_type == 'route' or relation_type == 'waterway' then
        return object:as_multilinestring()
    end
    return object:as_geometrycollection()
end

local function process_relation(object)
    insert_feature(object, nil, relation_members(object), relation_geometry(object))
end

function osm2pgsql.process_relation(object)
    process_relation(object)
end

function osm2pgsql.process_untagged_relation(object)
    process_relation(object)
end
