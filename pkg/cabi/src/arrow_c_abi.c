#include <stddef.h>
#include <stdint.h>

#define BLOODPBI_EINVAL 22

struct ArrowSchema {
    const char *format;
    const char *name;
    const char *metadata;
    int64_t flags;
    int64_t n_children;
    struct ArrowSchema **children;
    struct ArrowSchema *dictionary;
    void (*release)(struct ArrowSchema *);
    void *private_data;
};

struct ArrowArray {
    int64_t length;
    int64_t null_count;
    int64_t offset;
    int64_t n_buffers;
    int64_t n_children;
    const void **buffers;
    struct ArrowArray **children;
    struct ArrowArray *dictionary;
    void (*release)(struct ArrowArray *);
    void *private_data;
};

struct ArrowArrayStream {
    int (*get_schema)(struct ArrowArrayStream *, struct ArrowSchema *out);
    int (*get_next)(struct ArrowArrayStream *, struct ArrowArray *out);
    const char *(*get_last_error)(struct ArrowArrayStream *);
    void (*release)(struct ArrowArrayStream *);
    void *private_data;
};

extern int32_t bpbi_arrow_cb_get_schema(uint64_t handle, uint8_t *out_schema);
extern int32_t bpbi_arrow_cb_get_next(uint64_t handle, uint8_t *out_array);
extern uint64_t bpbi_arrow_cb_get_last_error(uint64_t handle);
extern void bpbi_arrow_cb_stream_release(uint64_t handle);
extern void bpbi_arrow_cb_parent_schema_release(uint64_t handle);
extern void bpbi_arrow_cb_child_schema_release(uint64_t handle);
extern void bpbi_arrow_cb_parent_array_release(uint64_t handle);
extern void bpbi_arrow_cb_child_array_release(uint64_t handle);

static const uint64_t ARROW_EMPTY_BUFFER[2] = {0u, 0u};
static const void *const ARROW_PARENT_NULL_BUFFERS[1] = {NULL};
static const char ARROW_STRUCT_FORMAT[] = "+s";
static const char ARROW_EMPTY_NAME[] = "";

static void zero_bytes(uint8_t *dst, size_t len) {
    volatile uint8_t *ptr = (volatile uint8_t *)dst;
    for (size_t i = 0; i < len; ++i) {
        ptr[i] = 0u;
    }
}

#if UINTPTR_MAX >= UINT64_MAX
static void *pack_handle(uint64_t handle, uint64_t slot_addr) {
    (void)slot_addr;
    return (void *)(uintptr_t)handle;
}

static uint64_t unpack_handle(void *private_data) {
    return (uint64_t)(uintptr_t)private_data;
}

uint64_t bloodpbi_c_needs_handle_slot(void) {
    return 0u;
}
#else
static void *pack_handle(uint64_t handle, uint64_t slot_addr) {
    (void)handle;
    return (void *)(uintptr_t)slot_addr;
}

static uint64_t unpack_handle(void *private_data) {
    return private_data ? *(const uint64_t *)private_data : 0u;
}

uint64_t bloodpbi_c_needs_handle_slot(void) {
    return 1u;
}
#endif

static void child_schema_release(struct ArrowSchema *schema) {
    if (!schema || !schema->release) {
        return;
    }
    uint64_t handle = unpack_handle(schema->private_data);
    schema->release = NULL;
    schema->private_data = NULL;
    if (handle != 0u) {
        bpbi_arrow_cb_child_schema_release(handle);
    }
}

static void parent_schema_release(struct ArrowSchema *schema) {
    if (!schema || !schema->release) {
        return;
    }
    if (schema->children) {
        for (int64_t i = 0; i < schema->n_children; ++i) {
            struct ArrowSchema *child = schema->children[i];
            if (child && child->release) {
                child->release(child);
            }
        }
    }
    uint64_t handle = unpack_handle(schema->private_data);
    schema->release = NULL;
    schema->private_data = NULL;
    if (handle != 0u) {
        bpbi_arrow_cb_parent_schema_release(handle);
    }
}

static void child_array_release(struct ArrowArray *array) {
    if (!array || !array->release) {
        return;
    }
    uint64_t handle = unpack_handle(array->private_data);
    array->release = NULL;
    array->private_data = NULL;
    if (handle != 0u) {
        bpbi_arrow_cb_child_array_release(handle);
    }
}

static void parent_array_release(struct ArrowArray *array) {
    if (!array || !array->release) {
        return;
    }
    if (array->children) {
        for (int64_t i = 0; i < array->n_children; ++i) {
            struct ArrowArray *child = array->children[i];
            if (child && child->release) {
                child->release(child);
            }
        }
    }
    uint64_t handle = unpack_handle(array->private_data);
    array->release = NULL;
    array->private_data = NULL;
    if (handle != 0u) {
        bpbi_arrow_cb_parent_array_release(handle);
    }
}

static int stream_get_schema(struct ArrowArrayStream *stream, struct ArrowSchema *out) {
    if (!stream || !out) {
        return BLOODPBI_EINVAL;
    }
    zero_bytes((uint8_t *)out, sizeof(struct ArrowSchema));
    if (!stream->release) {
        return BLOODPBI_EINVAL;
    }
    uint64_t handle = unpack_handle(stream->private_data);
    if (handle == 0u) {
        return BLOODPBI_EINVAL;
    }
    return (int)bpbi_arrow_cb_get_schema(handle, (uint8_t *)out);
}

static int stream_get_next(struct ArrowArrayStream *stream, struct ArrowArray *out) {
    if (!stream || !out) {
        return BLOODPBI_EINVAL;
    }
    zero_bytes((uint8_t *)out, sizeof(struct ArrowArray));
    if (!stream->release) {
        return BLOODPBI_EINVAL;
    }
    uint64_t handle = unpack_handle(stream->private_data);
    if (handle == 0u) {
        return BLOODPBI_EINVAL;
    }
    return (int)bpbi_arrow_cb_get_next(handle, (uint8_t *)out);
}

static const char *stream_get_last_error(struct ArrowArrayStream *stream) {
    if (!stream || !stream->release) {
        return NULL;
    }
    uint64_t handle = unpack_handle(stream->private_data);
    if (handle == 0u) {
        return NULL;
    }
    uint64_t addr = bpbi_arrow_cb_get_last_error(handle);
    return addr ? (const char *)(uintptr_t)addr : NULL;
}

static void stream_release(struct ArrowArrayStream *stream) {
    if (!stream || !stream->release) {
        return;
    }
    uint64_t handle = unpack_handle(stream->private_data);
    stream->release = NULL;
    stream->private_data = NULL;
    if (handle != 0u) {
        bpbi_arrow_cb_stream_release(handle);
    }
}

uint64_t bloodpbi_c_empty_buffer_addr(void) {
    return (uint64_t)(uintptr_t)ARROW_EMPTY_BUFFER;
}

uint64_t bloodpbi_c_slice_addr(const uint8_t *ptr) {
    return (uint64_t)(uintptr_t)ptr;
}

uint64_t bloodpbi_c_u64_slice_addr(const uint64_t *ptr) {
    return (uint64_t)(uintptr_t)ptr;
}

void bloodpbi_c_write_u64_at_addr(uint64_t addr, uint64_t value) {
    if (addr != 0u) {
        *(uint64_t *)(uintptr_t)addr = value;
    }
}

void bloodpbi_c_copy_from_addr(uint64_t base_addr, uint64_t offset, uint8_t *dst, size_t dst_len) {
    const uint8_t *src = (const uint8_t *)(uintptr_t)(base_addr + offset);
    for (size_t i = 0; i < dst_len; ++i) {
        dst[i] = src[i];
    }
}

void bloodpbi_c_zero_stream(uint8_t *out_stream) {
    zero_bytes(out_stream, sizeof(struct ArrowArrayStream));
}

void bloodpbi_c_init_stream(uint8_t *out_stream, uint64_t handle, uint64_t slot_addr) {
    struct ArrowArrayStream *stream = (struct ArrowArrayStream *)out_stream;
    stream->get_schema = stream_get_schema;
    stream->get_next = stream_get_next;
    stream->get_last_error = stream_get_last_error;
    stream->release = stream_release;
    stream->private_data = pack_handle(handle, slot_addr);
}

void bloodpbi_c_write_child_schema(
    uint64_t *child_structs,
    uint64_t *child_ptrs,
    uint64_t index,
    uint64_t format_addr,
    uint64_t name_addr,
    int64_t flags,
    uint64_t child_handle,
    uint64_t child_slot_addr
) {
    struct ArrowSchema *children = (struct ArrowSchema *)child_structs;
    struct ArrowSchema **ptrs = (struct ArrowSchema **)child_ptrs;
    struct ArrowSchema *child = &children[index];
    child->format = (const char *)(uintptr_t)format_addr;
    child->name = (const char *)(uintptr_t)name_addr;
    child->metadata = NULL;
    child->flags = flags;
    child->n_children = 0;
    child->children = NULL;
    child->dictionary = NULL;
    child->release = child_schema_release;
    child->private_data = pack_handle(child_handle, child_slot_addr);
    ptrs[index] = child;
}

void bloodpbi_c_init_parent_schema(
    uint8_t *out_schema,
    int64_t n_children,
    uint64_t child_ptrs_addr,
    uint64_t parent_handle,
    uint64_t parent_slot_addr
) {
    struct ArrowSchema *schema = (struct ArrowSchema *)out_schema;
    schema->format = ARROW_STRUCT_FORMAT;
    schema->name = ARROW_EMPTY_NAME;
    schema->metadata = NULL;
    schema->flags = 0;
    schema->n_children = n_children;
    schema->children = n_children > 0 ? (struct ArrowSchema **)(uintptr_t)child_ptrs_addr : NULL;
    schema->dictionary = NULL;
    schema->release = parent_schema_release;
    schema->private_data = pack_handle(parent_handle, parent_slot_addr);
}

void bloodpbi_c_write_buffer_ptrs(
    uint64_t *buf_ptrs,
    uint64_t n_buffers,
    uint64_t b0,
    uint64_t b1,
    uint64_t b2
) {
    const void **ptrs = (const void **)buf_ptrs;
    if (n_buffers >= 1u) {
        ptrs[0] = (const void *)(uintptr_t)b0;
    }
    if (n_buffers >= 2u) {
        ptrs[1] = (const void *)(uintptr_t)b1;
    }
    if (n_buffers >= 3u) {
        ptrs[2] = (const void *)(uintptr_t)b2;
    }
}

void bloodpbi_c_write_child_array(
    uint64_t *child_structs,
    uint64_t *child_ptrs,
    uint64_t index,
    int64_t length,
    int64_t null_count,
    int64_t offset,
    int64_t n_buffers,
    uint64_t buf_ptrs_addr,
    uint64_t child_handle,
    uint64_t child_slot_addr
) {
    struct ArrowArray *children = (struct ArrowArray *)child_structs;
    struct ArrowArray **ptrs = (struct ArrowArray **)child_ptrs;
    struct ArrowArray *child = &children[index];
    child->length = length;
    child->null_count = null_count;
    child->offset = offset;
    child->n_buffers = n_buffers;
    child->n_children = 0;
    child->buffers = (const void **)(uintptr_t)buf_ptrs_addr;
    child->children = NULL;
    child->dictionary = NULL;
    child->release = child_array_release;
    child->private_data = pack_handle(child_handle, child_slot_addr);
    ptrs[index] = child;
}

void bloodpbi_c_init_parent_array(
    uint8_t *out_array,
    int64_t length,
    int64_t n_children,
    uint64_t child_ptrs_addr,
    uint64_t parent_handle,
    uint64_t parent_slot_addr
) {
    struct ArrowArray *array = (struct ArrowArray *)out_array;
    array->length = length;
    array->null_count = 0;
    array->offset = 0;
    array->n_buffers = 1;
    array->n_children = n_children;
    array->buffers = (const void **)ARROW_PARENT_NULL_BUFFERS;
    array->children = n_children > 0 ? (struct ArrowArray **)(uintptr_t)child_ptrs_addr : NULL;
    array->dictionary = NULL;
    array->release = parent_array_release;
    array->private_data = pack_handle(parent_handle, parent_slot_addr);
}

void bloodpbi_c_zero_array(uint8_t *out_array) {
    zero_bytes(out_array, sizeof(struct ArrowArray));
}

int32_t bloodpbi_c_test_stream_get_schema(uint8_t *stream_bytes, uint8_t *out_schema) {
    struct ArrowArrayStream *stream = (struct ArrowArrayStream *)stream_bytes;
    if (!stream || !stream->get_schema) {
        return BLOODPBI_EINVAL;
    }
    return (int32_t)stream->get_schema(stream, (struct ArrowSchema *)out_schema);
}

int32_t bloodpbi_c_test_stream_get_next(uint8_t *stream_bytes, uint8_t *out_array) {
    struct ArrowArrayStream *stream = (struct ArrowArrayStream *)stream_bytes;
    if (!stream || !stream->get_next) {
        return BLOODPBI_EINVAL;
    }
    return (int32_t)stream->get_next(stream, (struct ArrowArray *)out_array);
}

uint64_t bloodpbi_c_test_stream_has_release(const uint8_t *stream_bytes) {
    const struct ArrowArrayStream *stream = (const struct ArrowArrayStream *)stream_bytes;
    return (stream && stream->release != NULL) ? 1u : 0u;
}

void bloodpbi_c_test_stream_release(uint8_t *stream_bytes) {
    struct ArrowArrayStream *stream = (struct ArrowArrayStream *)stream_bytes;
    if (stream && stream->release) {
        stream->release(stream);
    }
}

int64_t bloodpbi_c_test_schema_num_children(const uint8_t *schema_bytes) {
    const struct ArrowSchema *schema = (const struct ArrowSchema *)schema_bytes;
    return schema ? schema->n_children : -1;
}

void bloodpbi_c_test_schema_release(uint8_t *schema_bytes) {
    struct ArrowSchema *schema = (struct ArrowSchema *)schema_bytes;
    if (schema && schema->release) {
        schema->release(schema);
    }
}

int64_t bloodpbi_c_test_array_length(const uint8_t *array_bytes) {
    const struct ArrowArray *array = (const struct ArrowArray *)array_bytes;
    return (array && array->release != NULL) ? array->length : -1;
}

int64_t bloodpbi_c_test_array_num_children(const uint8_t *array_bytes) {
    const struct ArrowArray *array = (const struct ArrowArray *)array_bytes;
    return (array && array->release != NULL) ? array->n_children : -1;
}

void bloodpbi_c_test_array_release(uint8_t *array_bytes) {
    struct ArrowArray *array = (struct ArrowArray *)array_bytes;
    if (array && array->release) {
        array->release(array);
    }
}

void bloodpbi_c_test_steal_child_array(uint8_t *parent_bytes, int64_t index, uint8_t *dst_child_bytes) {
    struct ArrowArray *parent = (struct ArrowArray *)parent_bytes;
    struct ArrowArray *dst = (struct ArrowArray *)dst_child_bytes;
    struct ArrowArray *src = parent->children[index];
    *dst = *src;
    src->release = NULL;
}
