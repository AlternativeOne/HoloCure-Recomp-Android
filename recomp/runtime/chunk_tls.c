// Continuation flag for chunked giant functions (tools/codegen.py emit_chunked).
// Built with the shard rule (emulated TLS) so shards and runtime agree on its
// TLS access model.
__thread int rt_chunk_cont;
